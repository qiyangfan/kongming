"""重看打开用例(design D3):归属 → 当前轮 → 缓存,偏移归一与终态竞态收口。

与端点/服务解耦:router 只消费返回值,service 只做端口转接。
"""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass

from kongming.chat.domain_errors import SessionNotFound, TurnNotFound
from kongming.chat.ports import ChatRepo, TurnStateStore
from kongming.chat.replay import ReplayStore
from kongming.chat.stream_encode import is_terminal_payload
from kongming.chat.tenant_resolve import resolve_tenant

log = logging.getLogger(__name__)

_REPLAY_AFTER_RE = re.compile(r"^\d+-\d+$")


@dataclass(frozen=True)
class ReplayHandle:
    """重看句柄:回放帧(含偏移)+ 阻塞续读迭代器(心跳以 None 表示)。"""

    trace_id: str
    status: str
    frames: list[tuple[str, str]]
    tail: AsyncIterator[tuple[str, str] | None]


async def _owned(repo: ChatRepo, *, user_id: str, tenant_key: str | None, session_id: str) -> None:
    """归属校验(会话不存在/他人/他租户同形 SessionNotFound)。"""
    tenant_id, _resolved = await resolve_tenant(repo, user_id, tenant_key)
    owned = await repo.find_session_owned(
        session_id=session_id, user_id=user_id, tenant_id=tenant_id
    )
    if owned is None:
        raise SessionNotFound(session_id)


async def _load_frames(
    replay: ReplayStore,
    *,
    trace_id: str,
    session_id: str,
    status: str,
    after: str | None,
) -> tuple[list[tuple[str, str]], str | None]:
    """读回放帧并收回终态竞态;缓存故障同形 404。返回 (帧, 续读起点)。"""
    try:
        probe = await replay.exists(trace_id)
    except Exception as e:  # 缓存不可用按同形 404 收口(不泄露基础设施细节)
        log.warning("重看缓存探测失败 trace_id=%s", trace_id, exc_info=True)
        raise TurnNotFound(session_id) from e
    if not probe:
        raise TurnNotFound(session_id)
    try:
        frames = await replay.read(trace_id, after)
        # 终态提交与终态帧镜像之间的毫秒级竞态:短等重读,避免无终态截断流
        if status != "RUNNING" and frames and not is_terminal_payload(frames[-1][1]):
            for _ in range(3):
                await asyncio.sleep(0.05)
                extra = await replay.read(trace_id, frames[-1][0])
                frames.extend(extra)
                if extra and is_terminal_payload(extra[-1][1]):
                    break
    except Exception as e:  # 缓存读取失败同样按同形 404 收口
        log.warning("重看缓存读取失败 trace_id=%s", trace_id, exc_info=True)
        raise TurnNotFound(session_id) from e
    tail_after = frames[-1][0] if frames else after
    return frames, tail_after


async def open_replay(
    *,
    repo: ChatRepo,
    turns: TurnStateStore | None,
    replay: ReplayStore | None,
    user_id: str,
    tenant_key: str | None,
    session_id: str,
    after: str | None = None,
) -> ReplayHandle:
    """解析会话当前轮并打开重看:归属/轮/缓存任一缺失一律同形拒绝(防枚举)。"""
    if after is not None and not _REPLAY_AFTER_RE.match(after):
        after = None  # 非法偏移按从头回放,不把客户端脏值送到 Redis 触发 500
    await _owned(repo, user_id=user_id, tenant_key=tenant_key, session_id=session_id)
    turn = await turns.latest_turn(session_id=session_id) if turns is not None else None
    if turn is None or replay is None:
        raise TurnNotFound(session_id)
    trace_id = str(turn["trace_id"])
    frames, tail_after = await _load_frames(
        replay,
        trace_id=trace_id,
        session_id=session_id,
        status=str(turn["status"]),
        after=after,
    )
    return ReplayHandle(
        trace_id=trace_id,
        status=str(turn["status"]),
        frames=frames,
        tail=replay.tail(trace_id, tail_after),
    )

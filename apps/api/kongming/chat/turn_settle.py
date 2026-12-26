"""悬空轮单条收尾:已有应答则回填引用,否则落 FAILED 应答并回写(design D4)。"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from kongming.chat.finalize import AGENT_UNAVAILABLE_TEXT, dumps_bare_terminal
from kongming.chat.models import MessageMeta
from kongming.chat.replay import ReplayStore
from kongming.chat.repository import ChatRepository, SqlTurnStateStore

log = logging.getLogger(__name__)


async def settle_claimed_turn(
    session: AsyncSession, *, row: dict[str, object], replay: ReplayStore | None
) -> None:
    """收尾一个已认领(FAILED)的悬空轮;失败只回滚本行并告警。"""
    trace_id = str(row["trace_id"])
    session_id = str(row["session_id"])
    user_id = str(row["user_id"])
    repo = ChatRepository(session)
    turns = SqlTurnStateStore(session)
    try:
        existing = await repo.assistant_message_by_trace(trace_id=trace_id, user_id=user_id)
        if existing is not None:
            # 应答行已落定(如短路轮在收敛前崩溃):只回写引用,不重复写 FAILED
            await turns.attach_turn_message(
                trace_id=trace_id, session_id=session_id, message_id=str(existing["id"])
            )
            await session.commit()
        else:
            mid = await repo.insert_message(
                session_id=session_id,
                role="ASSISTANT",
                result_json=dumps_bare_terminal(AGENT_UNAVAILABLE_TEXT),
                summary=AGENT_UNAVAILABLE_TEXT,
                status="FAILED",  # 消息行状态(消息族),非轮终态
                meta=MessageMeta(trace_id=trace_id, stage_trace=[]),
            )
            await turns.attach_turn_message(
                trace_id=trace_id, session_id=session_id, message_id=mid
            )
            await repo.touch_session(session_id)
            await session.commit()
    except Exception:
        log.warning("悬空聊天轮收尾失败 trace_id=%s", trace_id, exc_info=True)
        await session.rollback()
    try:
        if replay is not None:
            await replay.delete(trace_id)
    except Exception:  # 重看缓存清理失败不影响收尾主流程(缓存过期自然失效)
        log.warning("悬空轮重看缓存清理失败 trace_id=%s", trace_id, exc_info=True)

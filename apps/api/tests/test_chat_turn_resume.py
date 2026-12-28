# pyright: reportPrivateUsage=false
"""聊天轮重看与崩溃收尾测试(add-chat-turn-resume)。

覆盖:chat_turns 约束与仓储 CAS/认领、Redis 重看缓存、重看端点(在途补看续播/
终态整段回放/越权与缓存过期 404 同形/Last-Event-ID 偏移)、启动扫描收尾、
三类收敛点轮终态与消息终态一致。
"""

import asyncio
import json
import re
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterator
from typing import Any, cast

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.seed import seed_all
from kongming.chat.dependencies import get_agent_client
from kongming.chat.redis_replay import RedisReplayStore, build_replay_store
from kongming.chat.repository import SqlTurnStateStore
from kongming.chat.service import ChatService
from kongming.chat.stage_trace import StageTraceCollector
from kongming.chat.stream_runner import AgentStreamConsumer, FrameQueue, _forward_process
from kongming.chat.stream_types import StreamFailure
from kongming.chat.turn_recovery import settle_dangling_turns
from kongming.config import get_settings
from kongming.db import get_sessionmaker
from kongming.main import app
from kongming.redis_client import get_redis
from kongming.uuid7 import uuid7
from tests.conftest import MakeUser
from tests.test_chat_query import _default_tenant_id, _pass_reply
from tests.test_chat_stream import (
    StreamFakeAgent,
    _frames_for,
    _install,
    _parse_sse,
    _user_with_chat_perm,
)
from tests.test_chat_turn_cancel import _stream_headers


@pytest.fixture
def fake_agent() -> Iterator[dict[str, StreamFakeAgent]]:
    holder: dict[str, StreamFakeAgent] = {}

    def _factory() -> StreamFakeAgent:
        return holder["agent"]

    app.dependency_overrides[get_agent_client] = _factory
    yield holder
    app.dependency_overrides.pop(get_agent_client, None)


async def _latest_session_id(session: AsyncSession, uid: str) -> str:
    return str(
        (
            await session.execute(
                text(
                    "SELECT id FROM public.chat_session WHERE user_id = :u"
                    " ORDER BY created_at DESC, id DESC LIMIT 1"
                ),
                {"u": uid},
            )
        ).scalar_one()
    )


async def _turn_row(session: AsyncSession, trace_id: str) -> dict[str, Any]:
    row = (
        (
            await session.execute(
                text(
                    "SELECT status, assistant_message_id, session_id FROM public.chat_turns"
                    " WHERE trace_id = :t"
                ),
                {"t": trace_id},
            )
        )
        .mappings()
        .one()
    )
    return dict(row)


class _GatedAgent(StreamFakeAgent):
    """可控流:先发一帧 stage 并等待放行,再发 result(用于在途补看续播)。"""

    def __init__(self) -> None:
        super().__init__(frames=[], reply=_pass_reply())
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def query_stream(
        self,
        *,
        on_frame: Callable[[str, str], Coroutine[Any, Any, None]],
        **kw: object,
    ) -> None:
        self.stream_calls.append(kw)
        await on_frame(
            "stage", json.dumps({"node": "understand", "status": "running", "retry_count": 0})
        )
        self.started.set()
        await self.release.wait()
        await on_frame("result", json.dumps(self.reply.__dict__))


# ============ 表结构与仓储 ============


async def test_chat_turns_schema_constraints(session: AsyncSession, make_user: MakeUser) -> None:
    await seed_all(session, get_settings())
    uid = await make_user("turn-schema")
    tid = await _default_tenant_id(session)
    sid = str(uuid7())
    await session.execute(
        text("INSERT INTO public.chat_session (id, user_id, tenant_id) VALUES (:i, :u, :t)"),
        {"i": sid, "u": uid, "t": tid},
    )
    await session.execute(
        text(
            "INSERT INTO public.chat_turns (id, trace_id, session_id, user_id, status)"
            " VALUES (:i, 'trace-s1', :s, :u, 'RUNNING')"
        ),
        {"i": str(uuid7()), "s": sid, "u": uid},
    )
    with pytest.raises(Exception):  # noqa: B017 唯一约束(重复 trace)
        await session.execute(
            text(
                "INSERT INTO public.chat_turns (id, trace_id, session_id, user_id, status)"
                " VALUES (:i, 'trace-s1', :s, :u, 'RUNNING')"
            ),
            {"i": str(uuid7()), "s": sid, "u": uid},
        )
    await session.rollback()
    with pytest.raises(Exception):  # noqa: B017 状态 CHECK(域外值拒绝)
        await session.execute(
            text(
                "INSERT INTO public.chat_turns (id, trace_id, session_id, user_id, status)"
                " VALUES (:i, 'trace-s2', :s, :u, 'ABORTED')"
            ),
            {"i": str(uuid7()), "s": sid, "u": uid},
        )
    await session.rollback()


async def test_turn_repo_lifecycle_and_claim(session: AsyncSession, make_user: MakeUser) -> None:
    await seed_all(session, get_settings())
    uid = await make_user("turn-repo")
    tid = await _default_tenant_id(session)
    sid = str(uuid7())
    await session.execute(
        text("INSERT INTO public.chat_session (id, user_id, tenant_id) VALUES (:i, :u, :t)"),
        {"i": sid, "u": uid, "t": tid},
    )
    repo = SqlTurnStateStore(session)
    assert await repo.insert_turn(trace_id="trace-r1", session_id=sid, user_id=uid) is True
    # trace 冲突:幂等跳过并返回 False(调用方换新值重试)
    assert await repo.insert_turn(trace_id="trace-r1", session_id=sid, user_id=uid) is False
    await session.commit()
    latest = await repo.latest_turn(session_id=sid)
    assert latest is not None and latest["trace_id"] == "trace-r1"
    assert latest["status"] == "RUNNING"

    # CAS:首个终态即权威,二次 settle 不覆盖
    await repo.settle_turn(
        trace_id="trace-r1", session_id=sid, status="COMPLETED", assistant_message_id=None
    )
    await repo.settle_turn(
        trace_id="trace-r1", session_id=sid, status="CANCELLED", assistant_message_id=None
    )
    await session.commit()
    assert (await repo.latest_turn(session_id=sid))["status"] == "COMPLETED"  # type: ignore[index]
    # 会话条件收口:trace 相同但会话不符不得越界改他人轮状态
    await repo.settle_turn(
        trace_id="trace-r1", session_id=str(uuid7()), status="FAILED", assistant_message_id=None
    )
    assert (await repo.latest_turn(session_id=sid))["status"] == "COMPLETED"  # type: ignore[index]

    # 认领:另一会话并发认领被 SKIP LOCKED 跳过;重复认领幂等
    await repo.insert_turn(trace_id="trace-r2", session_id=sid, user_id=uid)
    await session.commit()
    async with get_sessionmaker()() as other:
        other_repo = SqlTurnStateStore(other)
        claimed = await other_repo.claim_dangling_turns()
        await other.commit()
        assert [c["trace_id"] for c in claimed] == ["trace-r2"]
        assert (await other_repo.claim_dangling_turns()) == []
    assert (await repo.latest_turn(session_id=sid))["status"] == "FAILED"  # type: ignore[index]


# ============ Redis 重看缓存 ============


async def test_redis_replay_roundtrip_and_ttl() -> None:
    redis = get_redis()
    store = build_replay_store(redis, 60)
    trace_id = f"replay-{uuid7().hex}"
    assert await store.exists(trace_id) is False
    await store.append(trace_id, '{"type":"stage","data":{"node":"x"}}')
    await store.append(trace_id, '{"type":"result","data":{"ok":true}}')
    assert await store.exists(trace_id) is True
    frames = await store.read(trace_id, None)
    assert [json.loads(p)["type"] for _, p in frames] == ["stage", "result"]
    after_first = frames[0][0]
    # tail 的设计终止条件是「空读且键消失」;本用例没有生产写入者,键始终在,
    # 续读只会按粒度心跳下去——按帧数有界收口,只断言剩余帧及时送达
    tail_iter = cast("AsyncGenerator[tuple[str, str] | None]", store.tail(trace_id, after_first))
    payloads: list[str] = []
    while len(payloads) < 1:
        entry = await asyncio.wait_for(tail_iter.__anext__(), timeout=2)
        if entry is not None:
            payloads.append(entry[1])
    await tail_iter.aclose()
    assert [json.loads(p)["type"] for p in payloads] == ["result"]
    await store.finish(trace_id)
    ttl = await redis.ttl(f"chat:replay:{trace_id}")
    assert 0 < ttl <= 60
    await store.delete(trace_id)
    assert await store.exists(trace_id) is False


# ============ 重看端点 ============


async def test_replay_running_stream_continues_to_terminal(
    client: AsyncClient,
    session: AsyncSession,
    make_user: MakeUser,
    fake_agent: dict[str, StreamFakeAgent],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """在途轮:先回放已发 stage,续读段拿到终态帧后收束。

    ASGITransport 全额缓冲响应、无法在本进程内验证真实阻塞续读,续读队列的
    阻塞/心跳/过期语义由 `test_redis_replay_roundtrip_and_ttl` 直接覆盖;
    这里替换 tail 为「一条心跳 + 一个终态帧」验证端点生成器契约。
    """
    _uid, token = await _user_with_chat_perm(session, make_user, "replay-run")
    agent = _GatedAgent()
    _install(fake_agent, agent)
    live = asyncio.create_task(
        client.post(
            "/chat/query/stream",
            json={"question": "慢查询"},
            headers={**_stream_headers(token), "X-Trace-Id": "replay-running-1"},
            timeout=30,
        )
    )
    await asyncio.wait_for(agent.started.wait(), 5)
    sid = await _latest_session_id(session, _uid)
    assert (await _turn_row(session, "replay-running-1"))["status"] == "RUNNING"

    async def _fake_tail(self: object, trace_id: str, after: str | None):  # type: ignore[no-untyped-def]
        yield None  # 心跳(注释行,解析时忽略)
        yield ("9999999999999-0", json.dumps({"type": "result", "data": {"ok": True}}))

    monkeypatch.setattr(RedisReplayStore, "tail", _fake_tail)
    replay = await client.get(
        f"/chat/sessions/{sid}/stream", headers=_stream_headers(token, None), timeout=30
    )
    assert replay.status_code == 200
    # 重看响应回填被重看轮 trace(前端停止据此取消真正的在途轮)
    assert replay.headers["X-Trace-Id"] == "replay-running-1"
    assert [t for t, _ in _parse_sse(replay.text)] == ["stage", "result"]
    agent.release.set()
    live_resp = await asyncio.wait_for(live, 10)
    assert _parse_sse(live_resp.text)[-1][0] == "result"
    row = await _turn_row(session, "replay-running-1")
    assert row["status"] == "COMPLETED"


async def test_replay_terminal_replays_all_and_supports_after(
    client: AsyncClient,
    session: AsyncSession,
    make_user: MakeUser,
    fake_agent: dict[str, StreamFakeAgent],
) -> None:
    _uid, token = await _user_with_chat_perm(session, make_user, "replay-done")
    reply = _pass_reply()
    _install(fake_agent, StreamFakeAgent(_frames_for(reply), reply=reply))
    live = await client.post(
        "/chat/query/stream",
        json={"question": "有多少商品"},
        headers={**_stream_headers(token), "X-Trace-Id": "replay-done-1"},
    )
    live_frames = _parse_sse(live.text)
    sid = await _latest_session_id(session, _uid)
    replay = await client.get(f"/chat/sessions/{sid}/stream", headers=_stream_headers(token, None))
    assert replay.status_code == 200
    assert _parse_sse(replay.text) == live_frames
    ids = re.findall(r"^id: (.+)$", replay.text, flags=re.MULTILINE)
    assert ids and ids[-1]
    after = await client.get(
        f"/chat/sessions/{sid}/stream?after={ids[0]}",
        headers=_stream_headers(token, None),
    )
    assert _parse_sse(after.text) == live_frames[1:]
    by_header = await client.get(
        f"/chat/sessions/{sid}/stream",
        headers={**_stream_headers(token, None), "Last-Event-ID": ids[0]},
    )
    assert _parse_sse(by_header.text) == live_frames[1:]


async def test_replay_rejects_foreign_missing_and_expired(
    client: AsyncClient,
    session: AsyncSession,
    make_user: MakeUser,
    fake_agent: dict[str, StreamFakeAgent],
) -> None:
    _uid, token = await _user_with_chat_perm(session, make_user, "replay-own")
    _other, other_token = await _user_with_chat_perm(session, make_user, "replay-other")
    _install(fake_agent, StreamFakeAgent(_frames_for(_pass_reply()), reply=_pass_reply()))
    await client.post(
        "/chat/query/stream",
        json={"question": "有多少商品"},
        headers={**_stream_headers(token), "X-Trace-Id": "replay-404-1"},
    )
    sid = await _latest_session_id(session, _uid)
    # 越权与不存在同形 404(正文不泄露存在性)
    foreign = await client.get(
        f"/chat/sessions/{sid}/stream", headers=_stream_headers(other_token, None)
    )
    missing = await client.get(
        f"/chat/sessions/{uuid7()}/stream", headers=_stream_headers(token, None)
    )
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()
    # 缓存过期/被清 → 同形 404
    await build_replay_store(get_redis(), 60).delete("replay-404-1")
    expired = await client.get(f"/chat/sessions/{sid}/stream", headers=_stream_headers(token, None))
    assert expired.status_code == 404 and expired.json() == missing.json()


# ============ 崩溃收尾 ============


class _RecordingReplay:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def append(self, trace_id: str, payload: str) -> None: ...

    async def finish(self, trace_id: str) -> None: ...

    async def delete(self, trace_id: str) -> None:
        self.deleted.append(trace_id)

    async def exists(self, trace_id: str) -> bool:
        return True

    async def read(self, trace_id: str, after: str | None) -> list[tuple[str, str]]:
        return []

    def tail(self, trace_id: str, after: str | None):  # type: ignore[no-untyped-def]
        async def _empty():
            if False:
                yield None

        return _empty()


async def test_startup_scan_settles_dangling_and_is_idempotent(
    session: AsyncSession, make_user: MakeUser
) -> None:
    await seed_all(session, get_settings())
    uid = await make_user("turn-scan")
    tid = await _default_tenant_id(session)
    sid = str(uuid7())
    await session.execute(
        text("INSERT INTO public.chat_session (id, user_id, tenant_id) VALUES (:i, :u, :t)"),
        {"i": sid, "u": uid, "t": tid},
    )
    await session.execute(
        text(
            "INSERT INTO public.chat_turns (id, trace_id, session_id, user_id, status)"
            " VALUES (:i, 'trace-scan-1', :s, :u, 'RUNNING')"
        ),
        {"i": str(uuid7()), "s": sid, "u": uid},
    )
    await session.commit()
    replay = _RecordingReplay()
    assert await settle_dangling_turns(session, replay=replay) == 1  # type: ignore[arg-type]
    row = await _turn_row(session, "trace-scan-1")
    assert row["status"] == "FAILED" and row["assistant_message_id"]
    msg = (
        await session.execute(
            text(
                "SELECT status, summary, trace_id FROM public.chat_message"
                " WHERE id = CAST(:i AS uuid)"
            ),
            {"i": row["assistant_message_id"]},
        )
    ).one()
    assert msg[0] == "FAILED" and msg[1] and msg[2] == "trace-scan-1"
    assert replay.deleted == ["trace-scan-1"]
    assert await settle_dangling_turns(session, replay=replay) == 0  # 幂等


async def test_startup_scan_two_instances_claim_once(
    session: AsyncSession, make_user: MakeUser
) -> None:
    await seed_all(session, get_settings())
    uid = await make_user("turn-scan-2")
    tid = await _default_tenant_id(session)
    sid = str(uuid7())
    await session.execute(
        text("INSERT INTO public.chat_session (id, user_id, tenant_id) VALUES (:i, :u, :t)"),
        {"i": sid, "u": uid, "t": tid},
    )
    await session.execute(
        text(
            "INSERT INTO public.chat_turns (id, trace_id, session_id, user_id, status)"
            " VALUES (:i, 'trace-scan-2', :s, :u, 'RUNNING')"
        ),
        {"i": str(uuid7()), "s": sid, "u": uid},
    )
    await session.commit()
    async with get_sessionmaker()() as a, get_sessionmaker()() as b:
        claimed_a = await SqlTurnStateStore(a).claim_dangling_turns()
        await a.commit()
        claimed_b = await SqlTurnStateStore(b).claim_dangling_turns()
        await b.commit()
    assert len(claimed_a) == 1 and claimed_b == []


# ============ 三类收敛点 ============


async def test_stream_success_and_failure_settle_turn(
    client: AsyncClient,
    session: AsyncSession,
    make_user: MakeUser,
    fake_agent: dict[str, StreamFakeAgent],
) -> None:
    _uid, token = await _user_with_chat_perm(session, make_user, "turn-settle")
    reply = _pass_reply()
    _install(fake_agent, StreamFakeAgent(_frames_for(reply), reply=reply))
    ok = await client.post(
        "/chat/query/stream",
        json={"question": "有多少商品"},
        headers={**_stream_headers(token), "X-Trace-Id": "settle-ok"},
    )
    result = _parse_sse(ok.text)[-1][1]
    row = await _turn_row(session, "settle-ok")
    assert row["status"] == "COMPLETED"
    assert str(row["assistant_message_id"]) == result["message_id"]

    _install(fake_agent, StreamFakeAgent([], boom=True))
    bad = await client.post(
        "/chat/query/stream",
        json={"question": "供应商不可达"},
        headers={**_stream_headers(token), "X-Trace-Id": "settle-fail"},
    )
    assert _parse_sse(bad.text)[-1][0] == "error"
    failed = await _turn_row(session, "settle-fail")
    assert failed["status"] == "FAILED" and failed["assistant_message_id"]


async def test_cancel_endpoint_turn_already_settled_by_scan(
    client: AsyncClient,
    session: AsyncSession,
    make_user: MakeUser,
) -> None:
    """启动扫描收尾后的轮:取消端点按落库结果应答,不报「轮不存在」。"""
    uid, token = await _user_with_chat_perm(session, make_user, "turn-cancel-settled")
    tid = await _default_tenant_id(session)
    sid = str(uuid7())
    mid = str(uuid7())
    await session.execute(
        text("INSERT INTO public.chat_session (id, user_id, tenant_id) VALUES (:i, :u, :t)"),
        {"i": sid, "u": uid, "t": tid},
    )
    await session.execute(
        text(
            "INSERT INTO public.chat_message (id, session_id, role, status, summary, trace_id)"
            " VALUES (:m, :s, 'ASSISTANT', 'FAILED', '服务暂不可用', 'settled-trace')"
        ),
        {"m": mid, "s": sid},
    )
    await session.execute(
        text(
            "INSERT INTO public.chat_turns"
            " (id, trace_id, session_id, user_id, status, assistant_message_id)"
            " VALUES (:i, 'settled-trace', :s, :u, 'FAILED', :m)"
        ),
        {"i": str(uuid7()), "s": sid, "u": uid, "m": mid},
    )
    await session.commit()
    resp = await client.post(
        "/chat/query/stream/settled-trace/cancel", headers=_stream_headers(token, None)
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["outcome"] == "COMPLETED" and body["message_id"] == mid


# ============ 重看打开:偏移归一 / 缓存故障降级 / 终态竞态 ============


class _ReplayProbe:
    """重看缓存替身:按序返回预设帧,记录每次读取偏移。"""

    def __init__(self, frames_seq: list[list[tuple[str, str]]], *, fail_exists: bool = False):
        self._seq = frames_seq
        self._fail_exists = fail_exists
        self.afters: list[str | None] = []

    async def append(self, trace_id: str, payload: str) -> None: ...

    async def finish(self, trace_id: str) -> None: ...

    async def delete(self, trace_id: str) -> None: ...

    async def exists(self, trace_id: str) -> bool:
        if self._fail_exists:
            raise RuntimeError("redis down")
        return True

    async def read(self, trace_id: str, after: str | None) -> list[tuple[str, str]]:
        self.afters.append(after)
        return self._seq.pop(0) if self._seq else []

    def tail(self, trace_id: str, after: str | None):  # type: ignore[no-untyped-def]
        async def _empty():
            if False:
                yield None

        return _empty()


class _TurnProbe:
    def __init__(self, status: str) -> None:
        self._status = status

    async def latest_turn(self, *, session_id: str) -> dict[str, object] | None:
        return {"trace_id": "probe-trace", "status": self._status}


class _RepoProbe:
    async def find_default_tenant(self, *, user_id: str) -> tuple[str, str]:
        return "tenant-1", "default"

    async def find_session_owned(
        self, *, session_id: str, user_id: str, tenant_id: str
    ) -> str | None:
        return session_id


def _probe_service(replay: _ReplayProbe, status: str) -> ChatService:
    from typing import cast

    return ChatService(
        cast("Any", _RepoProbe()),
        cast("Any", object()),
        cast("Any", object()),
        replay=cast("Any", replay),
        turn_store=cast("Any", _TurnProbe(status)),
    )


async def test_open_replay_ignores_invalid_after() -> None:
    frames = [("1-0", '{"type":"stage","data":{}}'), ("2-0", '{"type":"result","data":{}}')]
    replay = _ReplayProbe([frames])
    handle = await _probe_service(replay, "COMPLETED").open_replay(
        user_id="u1", tenant_key=None, session_id="sid-1", after="not-an-id"
    )
    assert replay.afters == [None]  # 脏偏移按从头回放,不送 Redis
    assert [f[0] for f in handle.frames] == ["1-0", "2-0"]


async def test_open_replay_cache_failure_is_same_shape_404() -> None:
    from kongming.chat.domain_errors import TurnNotFound

    replay = _ReplayProbe([], fail_exists=True)
    with pytest.raises(TurnNotFound):
        await _probe_service(replay, "RUNNING").open_replay(
            user_id="u1", tenant_key=None, session_id="sid-1"
        )


async def test_open_replay_waits_out_terminal_mirror_race() -> None:
    """终态已提交、终态帧尚未镜像:短等重读,避免下发无终态截断流。"""
    first = [("1-0", '{"type":"stage","data":{}}')]
    second = [("2-0", '{"type":"result","data":{}}')]
    replay = _ReplayProbe([first, second])
    handle = await _probe_service(replay, "COMPLETED").open_replay(
        user_id="u1", tenant_key=None, session_id="sid-1"
    )
    assert [f[0] for f in handle.frames] == ["1-0", "2-0"]
    assert replay.afters == [None, "1-0"]


async def test_startup_scan_processes_all_batches(
    session: AsyncSession, make_user: MakeUser
) -> None:
    """悬空轮多于一批(limit=1)时继续扫描,不把剩余轮留到下次重启。"""
    await seed_all(session, get_settings())
    uid = await make_user("turn-scan-batch")
    tid = await _default_tenant_id(session)
    sid = str(uuid7())
    await session.execute(
        text("INSERT INTO public.chat_session (id, user_id, tenant_id) VALUES (:i, :u, :t)"),
        {"i": sid, "u": uid, "t": tid},
    )
    for trace in ("batch-1", "batch-2"):
        await session.execute(
            text(
                "INSERT INTO public.chat_turns (id, trace_id, session_id, user_id, status)"
                " VALUES (:i, :tr, :s, :u, 'RUNNING')"
            ),
            {"i": str(uuid7()), "tr": trace, "s": sid, "u": uid},
        )
    await session.commit()
    replay = _RecordingReplay()
    assert await settle_dangling_turns(session, replay=replay, limit=1) == 2  # type: ignore[arg-type]
    for trace in ("batch-1", "batch-2"):
        row = await _turn_row(session, trace)
        assert row["status"] == "FAILED" and row["assistant_message_id"]
    assert sorted(replay.deleted) == ["batch-1", "batch-2"]


async def test_replay_store_write_timeout_trips_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    """Redis 假死:单次写入有上界,超时后熔断窗口内直接跳过(不拖直播)。"""
    import time

    from kongming.chat import redis_replay as replay_mod

    class _HangingRedis:
        def __init__(self) -> None:
            self.calls = 0

        async def xadd(self, *a: object, **kw: object) -> str:
            self.calls += 1
            await asyncio.sleep(5)
            return "1-0"

    monkeypatch.setattr(replay_mod, "_OP_TIMEOUT_SEC", 0.01)
    fake = _HangingRedis()
    store = RedisReplayStore(fake, 60)  # type: ignore[arg-type]
    started = time.monotonic()
    await store.append("trace-slow", '{"type":"stage","data":{}}')
    assert time.monotonic() - started < 0.5  # 有界返回,不阻塞直播帧
    assert fake.calls == 1
    await store.append("trace-slow", '{"type":"stage","data":{}}')
    assert fake.calls == 1  # 熔断窗口内跳过


async def test_startup_scan_adopts_existing_assistant_row(
    session: AsyncSession, make_user: MakeUser
) -> None:
    """崩溃在「应答已落库、轮未收敛」之间:扫描只回写引用,不重复写 FAILED 行。"""
    await seed_all(session, get_settings())
    uid = await make_user("turn-scan-existing")
    tid = await _default_tenant_id(session)
    sid = str(uuid7())
    mid = str(uuid7())
    await session.execute(
        text("INSERT INTO public.chat_session (id, user_id, tenant_id) VALUES (:i, :u, :t)"),
        {"i": sid, "u": uid, "t": tid},
    )
    await session.execute(
        text(
            "INSERT INTO public.chat_message (id, session_id, role, status, summary, trace_id)"
            " VALUES (:m, :s, 'ASSISTANT', 'SUCCESS', '已有应答', 'scan-existing')"
        ),
        {"m": mid, "s": sid},
    )
    await session.execute(
        text(
            "INSERT INTO public.chat_turns (id, trace_id, session_id, user_id, status)"
            " VALUES (:i, 'scan-existing', :s, :u, 'RUNNING')"
        ),
        {"i": str(uuid7()), "s": sid, "u": uid},
    )
    await session.commit()
    replay = _RecordingReplay()
    assert await settle_dangling_turns(session, replay=replay) == 1  # type: ignore[arg-type]
    row = await _turn_row(session, "scan-existing")
    assert row["status"] == "FAILED" and str(row["assistant_message_id"]) == mid
    count = (
        await session.execute(
            text("SELECT count(*) FROM public.chat_message WHERE trace_id='scan-existing'")
        )
    ).scalar_one()
    assert count == 1  # 未新增 FAILED 行
    assert replay.deleted == ["scan-existing"]


async def test_replay_mirror_failure_does_not_block_live_path() -> None:
    """镜像失败/超时只降级:过程帧照常入直播队列,终态镜像调用不抛。"""

    class _BoomReplay(_RecordingReplay):
        async def append(self, trace_id: str, payload: str) -> None:
            raise RuntimeError("redis down")

    queue: FrameQueue = asyncio.Queue()
    await _forward_process(
        "stage",
        json.dumps({"node": "understand", "status": "running", "retry_count": 0}),
        queue,
        StageTraceCollector(),
        "trace-boom",
        cast("Any", _BoomReplay()),
    )
    frame = await asyncio.wait_for(queue.get(), 1)
    assert getattr(frame, "type", "") == "stage"  # 直播帧不受镜像故障影响
    consumer = AgentStreamConsumer(
        agent=cast("Any", None),
        stream_store_factory=None,
        finalizer=cast("Any", None),
        repo=cast("Any", None),
        replay=cast("Any", _BoomReplay()),
    )
    await consumer.mirror_terminal("trace-boom", StreamFailure(), enabled=True)  # 不上抛


async def test_oversized_inbound_trace_id_is_replaced(
    client: AsyncClient,
    session: AsyncSession,
    make_user: MakeUser,
    fake_agent: dict[str, StreamFakeAgent],
) -> None:
    """非法/超长入站 X-Trace-Id 不落库:中间件改用服务端生成的合法值。"""
    reply = _pass_reply()
    _install(fake_agent, StreamFakeAgent(_frames_for(reply), reply=reply))
    _uid, token = await _user_with_chat_perm(session, make_user, "bad-trace")
    bad = "x" * 100
    resp = await client.post(
        "/chat/query/stream",
        json={"question": "有多少商品"},
        headers={**_stream_headers(token, None), "X-Trace-Id": bad},
    )
    assert resp.status_code == 200
    header = resp.headers["X-Trace-Id"]
    assert header != bad and len(header) == 32


async def test_duplicate_inbound_trace_gets_server_value(
    client: AsyncClient,
    session: AsyncSession,
    make_user: MakeUser,
    fake_agent: dict[str, StreamFakeAgent],
) -> None:
    """入站 X-Trace-Id 重名:第二轮换服务端新值并在响应头回填,两轮各自建行。"""
    reply = _pass_reply()
    _install(fake_agent, StreamFakeAgent(_frames_for(reply), reply=reply))
    _uid, token = await _user_with_chat_perm(session, make_user, "dup-trace")
    first = await client.post(
        "/chat/query/stream",
        json={"question": "有多少商品"},
        headers={**_stream_headers(token, None), "X-Trace-Id": "dup-trace-1"},
    )
    second = await client.post(
        "/chat/query/stream",
        json={"question": "有多少商品"},
        headers={**_stream_headers(token, None), "X-Trace-Id": "dup-trace-1"},
    )
    assert first.headers["X-Trace-Id"] == "dup-trace-1"
    new_trace = second.headers["X-Trace-Id"]
    assert new_trace != "dup-trace-1" and len(new_trace) == 32
    count = (
        await session.execute(
            text("SELECT count(*) FROM public.chat_turns WHERE trace_id IN (:a, :b)"),
            {"a": "dup-trace-1", "b": new_trace},
        )
    ).scalar_one()
    assert count == 2


async def test_replay_invalid_session_uuid_is_404(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    """非 UUID 会话路径按不存在同形 404(不因类型转换 500)。"""
    _uid, token = await _user_with_chat_perm(session, make_user, "bad-sid")
    missing = await client.get(
        f"/chat/sessions/{uuid7()}/stream", headers=_stream_headers(token, None)
    )
    invalid = await client.get(
        "/chat/sessions/not-a-uuid/stream", headers=_stream_headers(token, None)
    )
    assert invalid.status_code == 404
    assert invalid.json() == missing.json()
    # 既有会话端点为 UUID 路径参数:非法值由框架 422 拒绝,不落到类型转换 500
    msgs = await client.get(
        "/chat/sessions/not-a-uuid/messages", headers=_stream_headers(token, None)
    )
    renamed = await client.patch(
        "/chat/sessions/not-a-uuid",
        json={"title": "x"},
        headers=_stream_headers(token, None),
    )
    deleted = await client.delete("/chat/sessions/not-a-uuid", headers=_stream_headers(token, None))
    assert [r.status_code for r in (msgs, renamed, deleted)] == [422, 422, 422]

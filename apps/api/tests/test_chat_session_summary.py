"""会话前情摘要:存储往返与后台任务收口(add-session-context-summary)。"""
# pyright: reportPrivateUsage=false

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.chat import summary_tasks
from kongming.chat.models import SessionSummaryState
from kongming.chat.ports import StreamStore
from kongming.chat.repository import ChatRepository, SqlSessionSummaryStore
from kongming.chat.service import ChatService
from kongming.chat.summary_tasks import (
    should_summarize,
    summarize_session,
    summary_messages,
)
from kongming.datasource.repository import SqlDatasourceRepo
from kongming.db import get_sessionmaker, uuid7


async def _mk_session(session: AsyncSession, user_id: str) -> str:
    tid = (
        await session.execute(
            text(
                "INSERT INTO public.sys_tenant (id, tenant_key, tenant_name)"
                " VALUES (gen_random_uuid(), :k, :n) RETURNING id"
            ),
            {"k": f"sum_{uuid7().hex[:8]}", "n": "摘要测试租户"},
        )
    ).scalar_one()
    sid = str(uuid7())
    await session.execute(
        text(
            "INSERT INTO public.chat_session (id, user_id, tenant_id, title)"
            " VALUES (:id, :u, :t, '摘要测试')"
        ),
        {"id": sid, "u": user_id, "t": str(tid)},
    )
    await session.commit()
    return sid


async def _add_message(
    session: AsyncSession, sid: str, *, role: str, question: str = "", summary: str = ""
) -> str:
    mid = str(uuid7())
    await session.execute(
        text(
            "INSERT INTO public.chat_message (id, session_id, role, question, summary, status)"
            " VALUES (:id, :s, :r, :q, :sum, 'SUCCESS')"
        ),
        {"id": mid, "s": sid, "r": role, "q": question or None, "sum": summary or None},
    )
    await session.commit()
    return mid


@pytest.mark.asyncio
async def test_summary_store_roundtrip(
    session: AsyncSession, make_user: Callable[..., Any]
) -> None:
    uid = await make_user("sum_user")
    sid = await _mk_session(session, uid)
    store = SqlSessionSummaryStore(session)
    state = await store.get_state(sid)
    assert state == SessionSummaryState(summary="", watermark=None, revision=0)

    await _add_message(session, sid, role="USER", question="第一问")
    last = await _add_message(session, sid, role="ASSISTANT", summary="第一答")
    rows = await store.messages_after(sid, None)
    assert [row["role"] for row in rows] == ["USER", "ASSISTANT"]
    assert str(rows[-1]["id"]) == last

    assert await store.cas_update(session_id=sid, seen_revision=0, summary="旧摘要", watermark=last)
    await session.commit()
    state = await store.get_state(sid)
    assert state is not None
    assert state.summary == "旧摘要"
    assert state.watermark == last
    assert state.revision == 1

    await _add_message(session, sid, role="USER", question="第二问")
    after = await store.messages_after(sid, last)
    assert len(after) == 1 and after[0]["question"] == "第二问"
    assert not await store.cas_update(
        session_id=sid, seen_revision=0, summary="过期写入", watermark=last
    )

    assert await store.get_summary("not-a-uuid") == ""
    assert await store.messages_after("not-a-uuid", None) == []


def test_summary_messages_and_threshold() -> None:
    rows: list[dict[str, object]] = [
        {"role": "USER", "question": "问一", "summary": None},
        {"role": "ASSISTANT", "question": None, "summary": "答一"},
        {"role": "ASSISTANT", "question": None, "summary": ""},  # 空回答跳过
    ]
    assert summary_messages(rows) == [
        {"role": "USER", "text": "问一"},
        {"role": "ASSISTANT", "text": "答一"},
    ]
    assert should_summarize(rows=rows[:2], min_messages=2, max_tokens=9999)
    assert not should_summarize(rows=rows[:2], min_messages=3, max_tokens=9999)
    assert should_summarize(rows=rows[:2], min_messages=3, max_tokens=1)


class _FakeStore:
    def __init__(
        self,
        *,
        state: SessionSummaryState,
        rows: list[dict[str, object]],
        cas_result: bool = True,
    ) -> None:
        self.state = state
        self.rows = rows
        self.cas_result = cas_result
        self.cas_calls: list[dict[str, object]] = []

    async def get_state(self, _sid: str) -> SessionSummaryState:
        return self.state

    async def messages_after(self, _sid: str, _watermark: str | None) -> list[dict[str, object]]:
        return self.rows

    async def cas_update(self, **kwargs: object) -> bool:
        self.cas_calls.append(kwargs)
        return self.cas_result


class _FakeAgent:
    def __init__(self, results: list[str | None]) -> None:
        self.results = results
        self.calls: list[dict[str, object]] = []

    async def summarize_session(self, **kwargs: object) -> str | None:
        self.calls.append(kwargs)
        return self.results.pop(0) if self.results else None


class _Ctx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> None:
        return None


@pytest.fixture
def fake_task_env(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _FakeStore]:
    def _install(store: _FakeStore) -> _FakeStore:
        class _Maker:
            def __call__(self) -> _Ctx:
                return _Ctx()

        monkeypatch.setattr(summary_tasks, "get_sessionmaker", _Maker)

        def _store_factory(_s: object) -> _FakeStore:
            return store

        monkeypatch.setattr(summary_tasks, "SqlSessionSummaryStore", _store_factory)
        return store

    return _install


def _rows(count: int) -> list[dict[str, object]]:
    return [
        {"id": str(uuid7()), "role": "USER", "question": f"问{i}", "summary": None}
        for i in range(count)
    ]


@pytest.mark.asyncio
async def test_summarize_session_generates_and_cas(
    fake_task_env: Callable[..., _FakeStore],
) -> None:
    rows = _rows(6)
    store = fake_task_env(
        _FakeStore(
            state=SessionSummaryState(summary="旧摘要", watermark="old-wm", revision=3),
            rows=rows,
        )
    )
    agent = _FakeAgent(["新摘要"])
    await summarize_session("sid", "tid", "tk", agent)  # type: ignore[arg-type]

    assert len(agent.calls) == 1
    assert agent.calls[0]["previous_summary"] == "旧摘要"
    assert store.cas_calls == [
        {
            "session_id": "sid",
            "seen_revision": 3,
            "summary": "新摘要",
            "watermark": str(rows[-1]["id"]),
        }
    ]


@pytest.mark.asyncio
async def test_summarize_session_below_threshold_no_llm(
    fake_task_env: Callable[..., _FakeStore],
) -> None:
    store = fake_task_env(_FakeStore(state=SessionSummaryState("", None, 0), rows=_rows(3)))
    agent = _FakeAgent(["不该生成"])
    await summarize_session("sid", "tid", "tk", agent)  # type: ignore[arg-type]
    assert agent.calls == [] and store.cas_calls == []


@pytest.mark.asyncio
async def test_summarize_session_retries_then_keeps_old(
    fake_task_env: Callable[..., _FakeStore],
) -> None:
    store = fake_task_env(_FakeStore(state=SessionSummaryState("旧", None, 1), rows=_rows(6)))
    agent = _FakeAgent([None, None])
    await summarize_session("sid", "tid", "tk", agent)  # type: ignore[arg-type]
    assert len(agent.calls) == 2
    assert store.cas_calls == []


@pytest.mark.asyncio
async def test_summarize_session_cas_conflict_is_silent(
    fake_task_env: Callable[..., _FakeStore],
) -> None:
    store = fake_task_env(
        _FakeStore(
            state=SessionSummaryState("旧", None, 1),
            rows=_rows(6),
            cas_result=False,
        )
    )
    await summarize_session("sid", "tid", "tk", _FakeAgent(["新"]))  # type: ignore[arg-type]
    assert len(store.cas_calls) == 1


@pytest.mark.asyncio
async def test_prepare_injects_summary_only_without_explicit_history(
    session: AsyncSession, make_user: Callable[..., Any]
) -> None:
    from kongming.chat.dependencies import _stream_store_factory
    from tests.test_chat_query import _pass_reply
    from tests.test_chat_stream import (
        StreamFakeAgent,
        _frames_for,
        _user_with_chat_perm,
    )

    uid, _token = await _user_with_chat_perm(session, make_user, "summary-inject")
    repo = ChatRepository(session)
    tenant = await repo.find_default_tenant(user_id=uid)
    assert tenant is not None
    tid, tkey = tenant
    sid = await repo.create_session(
        user_id=uid, tenant_id=tid, title="摘要注入", datasource_key="default"
    )
    await session.commit()
    summary_store = SqlSessionSummaryStore(session)
    assert await summary_store.cas_update(
        session_id=sid, seen_revision=0, summary="早期摘要", watermark=str(uuid7())
    )
    await session.commit()

    reply = _pass_reply()
    agent = StreamFakeAgent(_frames_for(reply), reply=reply)
    svc = ChatService(
        ChatRepository(session),
        cast("Any", agent),
        SqlDatasourceRepo(session),
        stream_store_factory=_stream_store_factory(cast("Any", agent)),
        summary_store=SqlSessionSummaryStore(session),
    )
    handle = await svc.start_stream(
        user_id=uid,
        tenant_key=tkey,
        question="后端补全轮",
        session_id=sid,
        persist=True,
        history=[],
        datasource_key="default",
    )
    await handle.task
    assert agent.stream_calls[-1]["history_summary"] == "早期摘要"

    handle = await svc.start_stream(
        user_id=uid,
        tenant_key=tkey,
        question="显式历史轮",
        session_id=sid,
        persist=True,
        history=["显式问句"],
        datasource_key="default",
    )
    await handle.task
    assert agent.stream_calls[-1]["history_summary"] == ""

    handle = await svc.start_stream(
        user_id=uid,
        tenant_key=tkey,
        question="临时轮",
        session_id=None,
        persist=False,
        history=[],
        datasource_key="default",
    )
    await handle.task
    assert agent.stream_calls[-1]["history_summary"] == ""


@pytest.mark.asyncio
async def test_summary_trigger_only_on_persisted_success(
    session: AsyncSession, make_user: Callable[..., Any]
) -> None:
    from tests.test_chat_query import _pass_reply
    from tests.test_chat_stream import StreamFakeAgent, _frames_for, _user_with_chat_perm

    uid, _token = await _user_with_chat_perm(session, make_user, "summary-trigger")
    calls: list[tuple[str, str, str]] = []

    async def _trigger(sid: str, tid: str, tk: str) -> None:
        calls.append((sid, tid, tk))

    @asynccontextmanager
    async def _factory() -> AsyncGenerator[StreamStore]:
        async with get_sessionmaker()() as s:
            yield StreamStore(repo=ChatRepository(s), trigger_session_summary=_trigger)

    reply = _pass_reply()
    agent = StreamFakeAgent(_frames_for(reply), reply=reply)
    svc = ChatService(
        ChatRepository(session),
        cast("Any", agent),
        SqlDatasourceRepo(session),
        stream_store_factory=_factory,
    )
    handle = await svc.start_stream(
        user_id=uid,
        tenant_key="default",
        question="成功后触发摘要",
        session_id=None,
        persist=True,
        history=[],
        datasource_key="default",
    )
    await handle.task
    await asyncio.sleep(0)
    assert len(calls) == 1 and calls[0][0] and calls[0][1] and calls[0][2] == "default"

    handle = await svc.start_stream(
        user_id=uid,
        tenant_key="default",
        question="临时对话不触发摘要",
        session_id=None,
        persist=False,
        history=[],
        datasource_key="default",
    )
    await handle.task
    await asyncio.sleep(0)
    assert len(calls) == 1

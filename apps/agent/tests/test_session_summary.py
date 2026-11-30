"""会话前情摘要:提示装配、输出收口与内部端点降级。"""

import pytest
from fastapi.testclient import TestClient

from kongming_agent import deps
from kongming_agent.llm import LlmError
from kongming_agent.main import app
from kongming_agent.session_summary import (
    build_summary_prompt,
    clean_summary,
)

INTERNAL = {"X-Internal-Token": "test-internal-token"}


class StubLlm:
    def __init__(self, reply: str = "", *, boom: bool = False) -> None:
        self.reply = reply
        self.boom = boom
        self.calls: list[tuple[str, str]] = []
        self.max_tokens_seen: int | None = None

    async def chat(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        **_kw: object,
    ) -> str:
        self.calls.append((system, user))
        self.max_tokens_seen = max_tokens
        if self.boom:
            raise LlmError("connect failed")
        return self.reply


def test_build_prompt_includes_previous_and_transcript() -> None:
    system, user = build_summary_prompt(
        "旧摘要",
        [
            {"role": "USER", "text": "问题一"},
            {"role": "ASSISTANT", "text": "回答一"},
        ],
    )
    assert "不推断" in system and "2000 字" in system
    assert "旧摘要" in user and "用户: 问题一" in user and "助手: 回答一" in user
    assert user.endswith("请输出更新后的摘要正文:")


def test_build_prompt_truncates_long_transcript() -> None:
    _, user = build_summary_prompt("", [{"role": "USER", "text": "长" * 20_000}])
    assert len(user) < 20_000
    assert "请输出更新后的摘要正文:" in user


def test_clean_summary_strips_fence_and_caps() -> None:
    assert clean_summary("```text\n摘要正文\n```") == "摘要正文"
    assert len(clean_summary("长" * 3000)) == 2000


def test_endpoint_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = StubLlm("合并摘要")
    monkeypatch.setattr(deps, "get_llm", lambda: stub)
    r = TestClient(app).post(
        "/internal/summarize-session",
        json={
            "previous_summary": "旧",
            "messages": [{"role": "USER", "text": "问"}],
            "trace_id": "t1",
            "tenant_key": "default",
        },
        headers=INTERNAL,
    )
    assert r.status_code == 200
    assert r.json() == {"generated": True, "summary": "合并摘要"}
    assert stub.max_tokens_seen == 700


def test_endpoint_llm_failure_degrades(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deps, "get_llm", lambda: StubLlm(boom=True))
    r = TestClient(app).post(
        "/internal/summarize-session",
        json={"messages": [{"role": "USER", "text": "问"}]},
        headers=INTERNAL,
    )
    assert r.status_code == 200
    assert r.json() == {"generated": False, "summary": ""}


def test_endpoint_requires_internal_token() -> None:
    r = TestClient(app).post("/internal/summarize-session", json={"messages": []})
    assert r.status_code == 403


def test_react_initial_prompt_includes_history_summary() -> None:
    from kongming_agent.graph.react.prompts import initial_user_prompt

    prompt = initial_user_prompt("当前问题", ["上一问"], history_summary="早期限定条件")
    assert prompt.startswith("更早轮次概要:\n早期限定条件\n\n")
    assert "历史问题:" in prompt


async def test_understand_prompt_includes_history_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kongming_agent import deps as agent_deps
    from kongming_agent.graph import nodes

    stub = StubLlm("补全问题")
    monkeypatch.setattr(agent_deps, "get_llm", lambda: stub)
    monkeypatch.setattr(nodes.deps, "get_llm", lambda: stub)
    await nodes.understand(
        {"question": "当前问题", "history": ["上一问"], "history_summary": "早期限定条件"}
    )
    _system, user = stub.calls[-1]
    assert "更早轮次概要" in user and "早期限定条件" in user

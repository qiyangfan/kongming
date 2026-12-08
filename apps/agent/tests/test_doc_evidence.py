# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportArgumentType=false, reportUnknownVariableType=false
"""文档答案覆盖与二次取证:纯函数口径 + 节点一次补检/恢复首次答案。"""

from typing import cast

import pytest

from kongming_agent import deps
from kongming_agent.apiclient import RagContext
from kongming_agent.graph.doc_evidence import coverage, gap_queries, should_retake
from kongming_agent.graph.doc_plan import doc_evidence as node_doc_evidence
from kongming_agent.graph.doc_plan import merge_doc_plans
from kongming_agent.graph.state import INTENT_DATA, INTENT_KNOWLEDGE

PLAN = {
    "clauses": [
        {
            "index": 0,
            "text": "哪个对象承载端点",
            "target_key": "endpointslice",
            "title": "EndpointSlice",
            "source": "profile",
        },
        {
            "index": 1,
            "text": "它引用哪些 Pod",
            "target_key": "endpointslice",
            "title": "EndpointSlice",
            "source": "pronoun",
        },
    ]
}


def _sources(doc: str) -> list[dict[str, str]]:
    return [{"doc_name": doc, "source_ref": f"{doc}.md §1", "citation_key": f"{doc}-ABCD"}]


def test_coverage_requires_target_document_for_linked_clause() -> None:
    covered, missing = coverage(PLAN, _sources("服务（Service）"))
    assert covered == 0
    assert len(missing) == 2
    covered, missing = coverage(PLAN, _sources("EndpointSlices"))
    assert covered == 2
    assert missing == []


def test_coverage_without_plan_falls_back_to_any_source() -> None:
    covered, missing = coverage(None, _sources("x"))
    assert covered == 0  # 无计划子句=无检查对象
    assert missing == []
    covered, missing = coverage({"clauses": [{"text": "x", "source": "none"}]}, [])
    assert covered == 0
    assert missing


def test_should_retake_only_for_linked_missing_clauses() -> None:
    _, missing = coverage(PLAN, [])
    assert should_retake(PLAN, missing) is True
    no_link = {"clauses": [{"text": "x", "source": "none"}]}
    _, missing = coverage(no_link, [])
    assert should_retake(no_link, missing) is False


def test_gap_queries_cap_and_dedupe() -> None:
    assert gap_queries(PLAN["clauses"], limit=1) == ["哪个对象承载端点 EndpointSlice"]


@pytest.mark.parametrize("source_field", ["sources", "related_references"])
async def test_doc_evidence_retakes_once_and_restores_first_answer(
    monkeypatch: pytest.MonkeyPatch, source_field: str
) -> None:
    class _Api:
        def __init__(self) -> None:
            self.calls = 0

        async def rag_retrieve(self, **kw):  # type: ignore[no-untyped-def]
            self.calls += 1
            return RagContext(
                schema_hint="",
                doc_hints=[
                    {
                        "source_ref": "EndpointSlice.md §1",
                        "content": "EndpointSlice 引用 Pod",
                        "citation_key": "endpointslice-ABCD",
                    }
                ],
            )

    api = _Api()
    monkeypatch.setattr(deps, "get_api", lambda: api)
    state = {
        "tenant_key": "default",
        "intent": INTENT_KNOWLEDGE,
        "summary": "文档未提及",
        "sources": [],
        "doc_hints": [{"source_ref": "服务（Service）.md §1", "content": "x"}],
        "doc_plan": PLAN,
        source_field: _sources("服务（Service）"),
    }
    out = await node_doc_evidence(state)  # type: ignore[arg-type]
    assert api.calls == 2  # 两个缺失子句,最多两条补检
    assert out["doc_retake_count"] == 1
    assert len(out["doc_hints"]) == 2
    assert out["doc_first_coverage"] == 0

    state2 = {
        **state,
        **out,
        "summary": "二次答案",
        "related_references": _sources("EndpointSlice"),
    }
    out2 = await node_doc_evidence(state2)  # type: ignore[arg-type]
    assert out2["doc_retake_done"] is True
    assert out2["summary"] == "文档未提及"
    assert out2["sources"] == state["sources"]
    assert out2["related_references"] == state.get("related_references", [])


async def test_doc_evidence_skips_data_and_attachment(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    class _Api:
        async def rag_retrieve(self, **kw):  # type: ignore[no-untyped-def]
            raise AssertionError("不应补检")

    monkeypatch.setattr(deps, "get_api", _Api)
    for extra in ({"intent": INTENT_DATA}, {"intent": INTENT_KNOWLEDGE, "has_attachments": True}):
        out = await node_doc_evidence({"tenant_key": "default", "doc_plan": PLAN, **extra})  # type: ignore[arg-type]
        assert out["doc_retake_done"] is True


def test_schema_hit_payload_uses_merged_plan() -> None:
    from kongming_agent.graph.nodes import _schema_hit_payload

    merged = {"clauses": [{"text": "原问"}, {"text": "子问"}]}
    ctx = RagContext(schema_hint="t(a int)", doc_plan={"clauses": [{"text": "原问"}]})
    assert _schema_hit_payload(ctx, [], merged)["doc_plan"] is merged
    # 旧控制面无计划时保持无键,不向下游写 None
    assert "doc_plan" not in _schema_hit_payload(RagContext(schema_hint="t(a int)"), [], None)


async def test_doc_answer_retake_summary_not_streamed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kongming_agent.graph import streams

    events: list[tuple[str, dict[str, object]]] = []

    def _capture(name: str, data: dict[str, object]) -> None:
        events.append((name, data))

    monkeypatch.setattr(streams, "emit_event", _capture)

    def _answer(_state: dict[str, object]) -> dict[str, object]:
        return {"summary": "答案"}

    node = streams.stage_wrapper("doc_answer", _answer)
    await node({"doc_retake_count": 1})  # type: ignore[arg-type]
    assert not [event for event in events if event[0] == "summary"]
    events.clear()
    await node({})  # type: ignore[arg-type]
    assert [event for event in events if event[0] == "summary"]


def test_doc_evidence_route_and_plan_merge() -> None:
    from kongming_agent.graph.build import _after_doc_evidence

    assert _after_doc_evidence({"doc_retake_done": True}) == "end"  # type: ignore[arg-type]
    assert _after_doc_evidence({}) == "doc_answer"  # type: ignore[arg-type]
    merged = merge_doc_plans(
        [
            {"clauses": [{"text": "原问子句", "target_key": "a"}], "rewritten_queries": ["q1"]},
            {"clauses": [{"text": "原问子句", "target_key": "a"}, {"text": "子问子句"}]},
            None,
        ]
    )
    assert merged is not None
    clauses = cast("list[object]", merged["clauses"])
    assert len(clauses) == 2
    assert merged["rewritten_queries"] == ["q1"]

"""文档检索计划合并、召回编排与答案级二次取证节点。

从 nodes.py 拆出,避免 NL2SQL 节点模块继续膨胀;检索计划缺失时全部按
无链接降级,不改变旧控制面的数据路径。
"""

import asyncio
from collections.abc import Sequence
from typing import cast

from kongming_agent import deps
from kongming_agent.apiclient import RagContext
from kongming_agent.graph.state import (
    DEFAULT_DATASOURCE_KEY,
    DOC_HINT_LIMIT,
    INTENT_KNOWLEDGE,
    AgentState,
)
from kongming_agent.graph.streams import emit_event


def merge_doc_plans(  # noqa: C901  # 计划合并按子句去重单点
    plans: Sequence[dict[str, object] | None],
) -> dict[str, object] | None:
    """原问计划优先;子问计划只补未出现的子句(按子句文本去重)。"""
    clauses: list[dict[str, object]] = []
    seen: set[str] = set()
    rewritten: list[str] = []
    for plan in plans:
        if not isinstance(plan, dict):
            continue
        raw = plan.get("clauses")
        if isinstance(raw, list):
            for item in cast("list[object]", raw):
                if not isinstance(item, dict):
                    continue
                clause = cast("dict[str, object]", item)
                text = str(clause.get("text") or "")
                if text and text not in seen:
                    seen.add(text)
                    clauses.append(clause)
        raw_q = plan.get("rewritten_queries")
        if isinstance(raw_q, list):
            for item in cast("list[object]", raw_q):
                query = str(item)
                if query and query not in rewritten:
                    rewritten.append(query)
    if not clauses and not rewritten:
        return None
    return {"clauses": clauses, "rewritten_queries": rewritten}


# 补检命中在合并时的预留名额上限(实际取 min(本值, 上限的 1/4),至少 1)
_EXTRA_RESERVE = 5


def _append_unique(merged: list[dict[str, str]], seen: set[str], hit: dict[str, str]) -> None:
    """按引用键去重追加;引用键缺失时以 source_ref+正文兜底,避免空键互相误合并。"""
    key = str(hit.get("citation_key") or "")
    dedupe = key or f"{hit.get('source_ref', '')}\n{hit.get('content', '')}"
    if dedupe in seen:
        return
    seen.add(dedupe)
    merged.append(hit)


def _merge_doc_hints(
    base: list[dict[str, str]], extras: Sequence[list[dict[str, str]]]
) -> list[dict[str, str]]:
    """原问命中在前,按引用键去重追加子查询命中;总量上限 DOC_HINT_LIMIT(20)。

    有补检时为补检预留 reserve 个名额:原问只占 DOC_HINT_LIMIT - reserve,
    补检没用满的名额回填原问溢出部分——既不让补检命中被整批丢弃,也不因
    补检而丢掉原问高位命中;总量任何情况下都不超过 DOC_HINT_LIMIT。"""
    reserve = min(_EXTRA_RESERVE, max(DOC_HINT_LIMIT // 4, 1)) if extras else 0
    merged: list[dict[str, str]] = []
    seen: set[str] = set()
    overflow: list[dict[str, str]] = []
    for hit in base:
        if len(merged) < DOC_HINT_LIMIT - reserve:
            _append_unique(merged, seen, hit)
        else:
            overflow.append(hit)
    for hit in (item for group in extras for item in group):
        if len(merged) >= DOC_HINT_LIMIT:
            break
        _append_unique(merged, seen, hit)
    for hit in overflow:
        if len(merged) >= DOC_HINT_LIMIT:
            break
        _append_unique(merged, seen, hit)
    return merged


async def recall_doc_hints(
    *,
    tenant_key: str,
    datasource_key: str,
    question: str,
    history: list[str],
    user_id: str | None,
    subqueries: list[str],
) -> tuple[RagContext | None, list[dict[str, str]], dict[str, object] | None]:
    """原问与子查询并行召回;返回文档段与合并计划。

    原问异常按既有语义上抛;子查询自含,不继承多轮历史。"""
    api = deps.get_api()

    async def _call(q: str, hist: list[str] | None) -> RagContext | None:
        return await api.rag_retrieve(
            tenant_key=tenant_key,
            datasource_key=datasource_key,
            question=q,
            history=hist,
            user_id=user_id,
        )

    if not subqueries:
        ctx = await _call(question, history)
        return (
            ctx,
            list(ctx.doc_hints) if ctx is not None else [],
            (ctx.doc_plan if ctx is not None else None),
        )
    results = await asyncio.gather(
        _call(question, history),
        *(_call(sub, None) for sub in subqueries),
        return_exceptions=True,
    )
    first = results[0]
    if isinstance(first, BaseException):
        raise first
    ctx = first
    extras = [list(r.doc_hints) for r in results[1:] if isinstance(r, RagContext)]
    base = list(ctx.doc_hints) if ctx is not None else []
    plans = [r.doc_plan for r in results if isinstance(r, RagContext)]
    return ctx, _merge_doc_hints(base, extras), merge_doc_plans(plans)


def doc_plan_clauses(plan: dict[str, object]) -> list[dict[str, object]]:
    """计划子句 → trace 投影(非法项跳过,不让观测面拖垮召回)。"""
    raw = plan.get("clauses")
    if not isinstance(raw, list):
        return []
    return [
        cast("dict[str, object]", item)
        for item in cast("list[object]", raw)
        if isinstance(item, dict)
    ]


async def doc_evidence(state: AgentState) -> dict[str, object]:
    """文档答案覆盖检查:缺失时补检一次;二次覆盖不升反降恢复首次答案。"""
    from kongming_agent.graph import doc_evidence as evidence_checks

    if (
        state.get("intent") != INTENT_KNOWLEDGE
        or state.get("has_attachments")
        or state.get("doc_retake_done")
    ):
        return {"doc_retake_done": True}
    plan = state.get("doc_plan")
    sources = list(state.get("sources") or [])
    covered, missing = evidence_checks.coverage(plan, sources)
    if not missing:
        return {"doc_retake_done": True, "doc_missing_clauses": []}
    if state.get("doc_retake_count", 0) > 0:
        first_coverage = int(state.get("doc_first_coverage") or 0)
        out: dict[str, object] = {
            "doc_retake_done": True,
            "doc_missing_clauses": missing,
        }
        first_sources = list(state.get("doc_first_sources") or [])
        if covered < first_coverage or not evidence_checks.has_new_sources(first_sources, sources):
            out["summary"] = str(state.get("doc_first_summary") or "")
            out["sources"] = first_sources
            out["related_references"] = state.get("doc_first_related_references") or []
        return out
    if not evidence_checks.should_retake(plan, missing):
        return {"doc_retake_done": True, "doc_missing_clauses": missing}
    queries = evidence_checks.gap_queries(missing)
    if not queries:
        return {"doc_retake_done": True, "doc_missing_clauses": missing}
    api = deps.get_api()
    results = await asyncio.gather(
        *(
            api.rag_retrieve(
                tenant_key=str(state.get("tenant_key") or ""),
                datasource_key=state.get("datasource_key", DEFAULT_DATASOURCE_KEY),
                question=query,
                history=None,
                user_id=state.get("user_id"),
            )
            for query in queries
        ),
        return_exceptions=True,
    )
    extras = [list(r.doc_hints) for r in results if isinstance(r, RagContext)]
    merged = _merge_doc_hints(list(state.get("doc_hints") or []), extras)
    emit_event(
        "trace",
        {
            "node": "doc_evidence",
            "fields": {
                "kind": "doc_retake",
                "missing": [str(item.get("text") or "") for item in missing],
                "queries": queries,
                "added": len(merged) - len(state.get("doc_hints") or []),
            },
        },
    )
    return {
        "doc_hints": merged,
        "doc_retake_count": 1,
        "doc_gap_queries": queries,
        "doc_first_summary": str(state.get("summary") or ""),
        "doc_first_sources": sources,
        "doc_first_related_references": state.get("related_references") or [],
        "doc_first_coverage": covered,
        "doc_missing_clauses": missing,
    }

"""生成 SQL 的语义预检、澄清与确定性自愈编排。"""

from __future__ import annotations

from kongming_agent import sqlamount, sqlattribution, sqlsemantic, sqltimebasis
from kongming_agent.graph.state import END_NO_DATA, FALLBACK_CLARIFY, AgentState, ValidationResult
from kongming_agent.graph.streams import emit_event
from kongming_agent.schemagraph import SchemaGraph, graph_for_prompt

# 一条 SQL 里可确定的绕行连接逐处改写的次数上限;超过说明形态复杂,交自愈
_MAX_DETOUR_REPAIRS = 3


def clarification_graph(graph: SchemaGraph, schema_hint: str) -> SchemaGraph:
    """时间口径澄清只看本轮召回/桥接图,不让完整图里的无关事件表参与提问。"""
    projected = graph_for_prompt(graph, schema_hint, include_outgoing=False)
    return projected if projected.tables else graph


def _clarify_turn(
    verdict: sqlsemantic.SemanticGuardResult,
    text: str,
    reason: str,
    options: list[str] | None = None,
) -> dict[str, object]:
    """澄清反问的终态产物:本轮不出 SQL,下一轮由控制面按澄清轮衔接。"""
    emit_event("trace", {"node": "validate", "fields": {"kind": "clarify", "reason": reason}})
    return {
        "validation": ValidationResult(passed=False, reason=verdict.render_reason()),
        "end_reason": END_NO_DATA,
        "error": text,
        "fallback_type": FALLBACK_CLARIFY,
        "clarify_options": options or [],
    }


def _semantic_clarification(
    state: AgentState, question: str, graph: SchemaGraph, verdict: sqlsemantic.SemanticGuardResult
) -> dict[str, object] | None:
    """时间口径歧义优先澄清;上轮已是澄清轮时不重复追问。"""
    if (
        sqlsemantic.CATEGORY_AMOUNT_TIME not in verdict.categories
        or state.get("last_fallback") == FALLBACK_CLARIFY
    ):
        return None
    clarify = sqltimebasis.time_basis_clarification(
        question, clarification_graph(graph, state.get("schema_hint") or "")
    )
    return None if clarify is None else _clarify_turn(verdict, clarify[0], "time_basis", clarify[1])


def _attribution_clarification(
    state: AgentState,
    question: str,
    graph: SchemaGraph,
    sql: str,
    verdict: sqlsemantic.SemanticGuardResult,
    max_retry: int,
) -> dict[str, object] | None:
    """归属绕行且重试预算将耗尽:列出候选归属让用户选,不给通用失败。

    自愈轮次全部留给定向修正(修正方向写明了外键列,模型多能照改);改到最后仍
    绕行,说明两种归属都说得通,该由用户定。"""
    if state.get("retry_count", 0) < max_retry or state.get("last_fallback") == FALLBACK_CLARIFY:
        return None
    clarify = sqlattribution.attribution_clarification(sql, graph, question)
    return None if clarify is None else _clarify_turn(verdict, clarify, "attribution")


def _drop(
    result: sqlsemantic.SemanticGuardResult, category: str
) -> sqlsemantic.SemanticGuardResult:
    violations = tuple(item for item in result.violations if item.category != category)
    return sqlsemantic.SemanticGuardResult(passed=not violations, violations=violations)


def _clean(sql: str, graph: SchemaGraph, question: str) -> bool:
    """改写后的 SQL 必须通过全部预检才采纳;任何一项不过都交回自愈。"""
    return (
        sqlsemantic.validate_semantics(sql, graph, question).passed
        and sqlsemantic.validate_bridge_joins(sql, graph, question).passed
        and sqlamount.validate_amount_source(sql, graph, question).passed
    )


def _semantic_autofix(
    sql: str,
    graph: SchemaGraph,
    question: str,
    verdict: sqlsemantic.SemanticGuardResult,
) -> dict[str, object] | None:
    """结构可确定的违规直接改写,不耗自愈轮次;其余返回 None 交给 selfheal。"""
    categories = set(verdict.categories)
    repaired: str | None = None
    if categories == {sqlsemantic.CATEGORY_FANOUT}:
        repaired = sqlsemantic.repair_event_count_fanout(sql, graph)
    elif sqlsemantic.CATEGORY_BRIDGE_JOIN in categories:
        # 归属绕行与桥接丢行常同时指向同一处改法(基表自己的外键),不必先让模型重写
        repaired = sqlsemantic.repair_bridge_join(sql, graph, question)
    if repaired is None and sqlsemantic.CATEGORY_ATTRIBUTION in categories:
        repaired = _repair_attribution(sql, graph, question)
    if repaired is None or not _clean(repaired, graph, question):
        return None
    emit_event(
        "trace",
        {
            "node": "validate",
            "fields": {"kind": "semantic_autofix", "categories": verdict.categories},
        },
    )
    out: dict[str, object] = {
        "generated_sql": repaired,
        "validation": ValidationResult(passed=True),
        # 始终写回(含空列表):上一条 SQL 的口径说明不能留给改写后的 SQL
        "attribution_notes": sqlattribution.attribution_notes(repaired, graph, question),
    }
    return out


def _repair_attribution(sql: str, graph: SchemaGraph, question: str) -> str | None:
    """逐处把绕行连接换成默认归属路径,直到通过全部预检;仍不过就交回自愈。"""
    current = sql
    for _ in range(_MAX_DETOUR_REPAIRS):
        step = sqlattribution.repair_attribution_join(current, graph, question)
        if step is None:
            return None
        current = step
        if _clean(current, graph, question):
            return current
    return None


def semantic_guard(
    state: AgentState, sql: str, graph: SchemaGraph, *, max_retry: int
) -> dict[str, object] | None:
    """跑语义规则、金额来源与完整图桥接预检;违规时返回反问、终态或自愈输入。"""
    question = state.get("resolved_question") or state["question"]  # pyright: ignore[reportTypedDictNotRequiredAccess]
    # 语义预检使用完整图:召回投影只服务提示词,不能拿它做表/列/角色校验,
    # 否则模型写入未召回的真实表时会绕过列校验与扇出/归属规则。
    normal = sqlsemantic.validate_semantics(sql, graph, question)
    if sqlsemantic.CATEGORY_ATTRIBUTION in normal.categories and sqlattribution.named_route(
        sql, graph, question
    ):
        # 问句点名了这条归属路径(哪怕只说了表说明的一部分):按问句口径放行
        normal = _drop(normal, sqlsemantic.CATEGORY_ATTRIBUTION)
    bridge = sqlsemantic.validate_bridge_joins(sql, graph, question)
    amount = sqlamount.validate_amount_source(sql, graph, question)
    violations = (*normal.violations, *bridge.violations, *amount.violations)
    verdict = sqlsemantic.SemanticGuardResult(passed=not violations, violations=violations)
    emit_event(
        "trace",
        {
            "node": "guard",
            "fields": {
                "kind": "semantic_guard",
                "verdict": "pass" if verdict.passed else "reject",
                "categories": verdict.categories,
            },
        },
    )
    if verdict.passed:
        return None
    # 时间口径两可先问用户;能确定改对的直接改,改到最后仍绕行才反问候选归属
    clarified = _semantic_clarification(state, question, graph, verdict)
    if clarified is not None:
        return clarified
    fixed = _semantic_autofix(sql, graph, question, verdict)
    if fixed is not None:
        return fixed
    if sqlsemantic.CATEGORY_ATTRIBUTION in verdict.categories:
        asked = _attribution_clarification(state, question, graph, sql, verdict, max_retry)
        if asked is not None:
            return asked
    return {"validation": ValidationResult(passed=False, reason=verdict.render_reason())}

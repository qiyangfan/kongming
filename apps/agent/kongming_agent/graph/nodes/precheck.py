"""本地预检节点:轻量四规则;权威校验在 api 防火墙,不复刻。"""

from kongming_agent import sqlattribution, sqlguard
from kongming_agent.graph.nodes.constants import MAX_RETRY
from kongming_agent.graph.nodes.sqlgen import question_of
from kongming_agent.graph.semantic_guard import semantic_guard
from kongming_agent.graph.state import END_BLOCKED, AgentState, ValidationResult
from kongming_agent.graph.streams import emit_event
from kongming_agent.schemagraph import state_graph
from kongming_agent.settings import Settings
from kongming_agent.sqlprecheck import repair_distinct_order


# ── 节点4:本地预检(轻量四规则;权威校验在 api 防火墙,不复刻)──
# 解析走 liannu 引擎适配(模式化:影子对拍/切主/降级),判定语义不变
def validate(state: AgentState) -> dict[str, object]:
    sql = state.get("generated_sql") or ""
    graph = state_graph(state.get("schema_graph"))
    if not sql.strip():
        result = ValidationResult(passed=False, reason="EMPTY_SQL")
    else:
        result = sqlguard.validate(sql)
        if result.passed:
            repaired = repair_distinct_order(sql)
            if repaired is not None and repaired != sql:
                sql = repaired
                emit_event(
                    "trace", {"node": "validate", "fields": {"kind": "distinct_order_autofix"}}
                )
            if graph is not None and Settings().sql_semantic_guard:
                early = semantic_guard(state, sql, graph, max_retry=MAX_RETRY)
                if early is not None:
                    return early
    out: dict[str, object] = {"validation": result}
    if sql != (state.get("generated_sql") or ""):
        out["generated_sql"] = sql
    if result.passed and graph is not None and Settings().sql_semantic_guard:
        out["attribution_notes"] = sqlattribution.attribution_notes(sql, graph, question_of(state))
    if not result.passed and result.permission_block:
        out["end_reason"] = END_BLOCKED
        out["error"] = result.reason
    return out

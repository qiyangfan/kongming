"""自愈节点:重试计数并把失败原因写回 error 供 generate 修正。"""

from kongming_agent.graph.nodes.constants import MAX_RETRY
from kongming_agent.graph.state import (
    END_RETRY_EXHAUSTED,
    VERDICT_PASS,
    AgentState,
)


# ── 节点6:自愈(计数 + 失败原因写 error 喂回 generate)──
def selfheal(state: AgentState) -> dict[str, object]:
    reason = state.get("error") or ""
    validation = state.get("validation")
    execution = state.get("execution")
    if validation is not None and not validation.passed:
        # validate 拦的是本轮新 SQL,优先于上一轮残留的 execution 结果
        reason = f"SQL 预检未过：{validation.reason}"
    elif execution is not None and execution.verdict != VERDICT_PASS:
        reason = execution.reason or f"执行失败({execution.verdict})"
    retry_count = state.get("retry_count", 0)
    if retry_count >= MAX_RETRY:
        # 预算耗尽:不增计数(计数=已实际发起的重试次数),标终态由路由收束
        return {"error": reason, "end_reason": END_RETRY_EXHAUSTED}
    return {"error": reason, "retry_count": retry_count + 1}

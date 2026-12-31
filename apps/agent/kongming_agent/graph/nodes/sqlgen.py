"""SQL 生成节点:提示装配、哨兵短路与 LLM 调用。"""

from kongming_agent import deps
from kongming_agent.graph.dialogue import is_no_data_sentinel
from kongming_agent.graph.nodes.constants import EMPTY_HINT, NO_DATA_ERROR
from kongming_agent.graph.nodes.generate_prompt import assemble_generate_user_prompt
from kongming_agent.graph.prompts import SQL_GEN_SYSTEM
from kongming_agent.graph.selfheal import selfheal_guidance as _selfheal_guidance
from kongming_agent.graph.semantic_guard import clarification_graph
from kongming_agent.graph.state import (
    END_NO_DATA,
    FALLBACK_CLARIFY,
    AgentState,
)
from kongming_agent.graph.streams import emit_event
from kongming_agent.schemagraph import (
    format_prompt_hint,
    graph_for_prompt,
    state_graph,
)
from kongming_agent.sqlquery import complete_hint
from kongming_agent.sqltimebasis import time_basis_clarification as sqltimebasis_clarification


def clean_sql(raw: str) -> str:
    """剥 LLM 输出的 markdown 标记(```sql ... ```)。"""
    sql = raw.strip().strip("`").strip()
    if sql.lower().startswith("sql\n"):
        sql = sql[4:]
    return sql.strip()


# ── 节点3:SQL 生成 ──


def _sql_hints(state: AgentState) -> dict[str, str]:
    """收集生成提示的各参考段(空段保留空串,渲染期再决定痕迹)。"""
    graph = state_graph(state.get("schema_graph"))
    schema = complete_hint(state.get("schema_hint") or "", state.get("error") or "", graph)
    return {
        "schema": schema if schema.strip() else EMPTY_HINT,
        # 结构化事实段:角色/主键/外键;只注入召回与桥接表,完整图留给语义预检
        "graph": (format_prompt_hint(graph_for_prompt(graph, schema)) if graph is not None else ""),
        # 记忆提示放在表结构前；为空时不改变提示词。
        "memory": (state.get("memory_hint") or "").strip(),
        # 会话前情摘要（可裁段；为空时不改变提示词）。
        "summary": (state.get("history_summary") or "").strip(),
        # 关系和指标提示放在表结构与历史 SQL 之间；为空时不改变提示词。
        "relations": (state.get("relations_hint") or "").strip(),
        "metric": (state.get("metric_hints") or "").strip(),
        # 历史成功 SQL 段:召回命中时拼在表结构之后——人类验证过的 SQL 置信度
        # 高于表说明内嵌示例(强 few-shot);系统模板资产零改动,只动 user 拼接。
        "history": (state.get("history_sql") or "").strip(),
        # skill-pack 两段(可空;零段零痕迹)
        "skill_terms": (state.get("skill_terms") or "").strip(),
        "skill_examples": (state.get("skill_examples") or "").strip(),
    }


def question_of(state: AgentState) -> str:
    """本轮生成与校验用的问句:指代消解产物优先,没有则用原问句。

    SQL/汇总提示里改写问句按「内部意图提示」使用(措辞以用户原始问题为准),
    与检索侧的单轮原问口径并不冲突,故此处保持既有语义。
    """
    return state.get("resolved_question") or state["question"]  # pyright: ignore[reportTypedDictNotRequiredAccess]


async def generate(state: AgentState) -> dict[str, object]:
    question = question_of(state)
    # 意图路由看不到 schema;事件时间与金额时间都可用且问句只说了「按月」
    # 时,生成前先反问一次。上一轮已是澄清轮则不再追问(防循环),由历史补全。
    graph_for_clarify = state_graph(state.get("schema_graph"))
    if (
        graph_for_clarify is not None
        and not state.get("error")
        and state.get("retry_count", 0) == 0
        and state.get("last_fallback") != FALLBACK_CLARIFY
    ):
        clarify_graph = clarification_graph(graph_for_clarify, state.get("schema_hint") or "")
        clarification = sqltimebasis_clarification(question, clarify_graph)
        if clarification:
            emit_event(
                "trace",
                {"node": "generate", "fields": {"kind": "clarify", "reason": "time_basis"}},
            )
            return {
                "end_reason": END_NO_DATA,
                "error": clarification[0],
                "fallback_type": FALLBACK_CLARIFY,
                "clarify_options": clarification[1],
            }
    hints = _sql_hints(state)
    extra = ""
    error = state.get("error") or ""
    if error:
        # 自愈:把上次错误喂回 LLM;按错误形态附加针对性修正指令
        # (别名/列/表分类;列错不引向表哨兵出口,机械错不再同因连败)
        extra = f"\n\n上次生成的 SQL 有误：{error}\n请修正。"
        guidance = _selfheal_guidance(error)
        if guidance:
            extra += guidance
    # 装配预算(窗口 − 预留输出 − 安全边际,按 SQL_GEN 生效模型解析)。
    # 预算内逐字;超限按段优先级收敛(证据尾端首位豁免/纪律与问句不截);
    # 触发即随 trace 事件下发(可观测,SHALL NOT 静默降质);不可切段本身超预算
    # → PromptBudgetExceeded(如实失败分支,可归因)
    llm = deps.get_llm()
    budget = llm.prompt_budget("SQL_GEN")
    user, cut, estimated = assemble_generate_user_prompt(
        question=question,
        memory_hint=hints["memory"],
        schema_hint=hints["schema"],
        relations_hint=hints["relations"],
        metric_hints=hints["metric"],
        skill_terms=hints["skill_terms"],
        skill_examples=hints["skill_examples"],
        history_sql=hints["history"],
        extra=extra,
        budget_tokens=budget,
        graph_hint=hints["graph"],
        history_summary=hints["summary"],
    )
    if cut:
        emit_event(
            "trace",
            {
                "node": "generate",
                "fields": {
                    "kind": "prompt_budget",
                    "budget_tokens": budget,
                    "estimated_tokens": estimated,
                    "cut": cut,
                },
            },
        )
    sql = await llm.chat(
        SQL_GEN_SYSTEM,
        user,
        temperature=0.1,
        task="SQL_GEN",
        trace_id=state.get("trace_id"),
        tenant_key=state.get("tenant_key"),
    )
    # 哨兵=模型如实说明知识未覆盖——短路产物直达失败终态,
    # 不进 validate/execute、不进自愈(零执行零重试;路由见 build._after_generate)
    if is_no_data_sentinel(sql):
        return {"generated_sql": "", "error": NO_DATA_ERROR, "end_reason": END_NO_DATA}
    # 生成成功即清掉上轮错误(错误已消费)
    return {"generated_sql": clean_sql(sql), "error": ""}

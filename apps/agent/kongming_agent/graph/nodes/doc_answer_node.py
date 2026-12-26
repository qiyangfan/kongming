"""文档答节点:按召回文档/图片描述作答,不执行 SQL。"""

import logging
from typing import cast

from kongming_agent import deps
from kongming_agent.graph.doc_answer_prompt import build_doc_prompt, sanitize_doc_sources
from kongming_agent.graph.nodes.constants import NO_DATA_ERROR
from kongming_agent.graph.question import effective_question
from kongming_agent.graph.state import (
    END_NO_DATA,
    INTENT_DATA,
    AgentState,
    ExecutionResult,
)

log = logging.getLogger(__name__)


async def doc_answer(state: AgentState) -> dict[str, object]:
    """根据文档或图片描述回答问题，不执行 SQL。

    图片问答使用原始问句，避免指代改写丢失图片描述。
    """
    doc_hints = state.get("doc_hints") or []
    llm = deps.get_llm()
    budget_fn = getattr(llm, "prompt_budget", None)
    budget = cast("int | None", budget_fn("DOC_ANSWER")) if callable(budget_fn) else None
    system, user, injected = build_doc_prompt(state, doc_hints, budget_tokens=budget)
    # LlmError 不在此吞掉:上抛经 _run_graph 统一收敛 llm_unavailable
    # (success=False)——吞掉后以 PASS+「文档中未提及相关内容。」出链,
    # 服务故障被表述为内容缺失,属伪造终态。事实型文档答固定 0 温度,
    # 减少多来源问题的引用选择抽样。
    answer = await llm.chat(
        system,
        user,
        temperature=0.0,
        task="DOC_ANSWER",
        trace_id=state.get("trace_id"),
        tenant_key=state.get("tenant_key"),
    )
    summary = answer or "文档中未提及相关内容。"
    summary, sources, related_references = sanitize_doc_sources(
        summary, injected, question=effective_question(state)
    )
    if doc_hints and not sources:
        log.warning("doc_answer 无合法引用(下发键数=%d)", len(injected))
    # data 意图原本要求取数;无表结构,或 SQL 生成器已表明没有相关表时,才回退
    # 文档。文档若连一条可引用来源都没有,说明它并未覆盖问题,不能把「未提及」
    # 包装成成功终态——保持数据态 NO_DATA,避免负例/实体错配被文档兜底吞掉。
    no_usable_schema = (
        not (state.get("schema_hint") or "").strip() or state.get("end_reason") == END_NO_DATA
    )
    if (
        state.get("intent") == INTENT_DATA
        and not state.get("has_attachments")
        and doc_hints
        and not sources
        and no_usable_schema
    ):
        return {"end_reason": END_NO_DATA, "error": NO_DATA_ERROR, "sources": []}
    out: dict[str, object] = {
        "execution": ExecutionResult(verdict="PASS", columns=[], rows=[]),
        "summary": summary,
        "insights": [],
        "stats": {},
        "sources": sources,  # 结构化来源(空=SQL 道/无命中)
        "related_references": related_references,
    }
    if state.get("end_reason") == END_NO_DATA:
        # 从哨兵回退到文档回答时覆盖失败终态,否则 PASS 仍会带 no_data。
        out["end_reason"] = ""
        out["error"] = ""
    return out

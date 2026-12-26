"""问题理解节点:多轮指代消解与单轮改写。"""

from kongming_agent import deps
from kongming_agent.graph.dialogue import (
    CHITCHAT_REPLIES,
    is_dialogue_reply,
    note_dialogue_passthrough,
    reply_family,
)
from kongming_agent.graph.nodes.constants import MAX_HISTORY
from kongming_agent.graph.prompts import (
    UNDERSTAND_MULTI_SYSTEM,
    UNDERSTAND_SINGLE_SYSTEM,
)
from kongming_agent.graph.state import (
    END_NO_DATA,
    FALLBACK_CHITCHAT,
    AgentState,
)


# ── 节点1:问题理解(多轮指代消解/单轮改写)──
async def understand(state: AgentState) -> dict[str, object]:
    # 入口 state 恒写入 question(main._initial_state);缺键属编程错误,保留下标
    question = state["question"]  # pyright: ignore[reportTypedDictNotRequiredAccess]
    # 复语直通——零模型调用、零检索、零执行,以族别中性文案作答并标记
    # CHITCHAT(招呼/致谢不是数据问题,SHALL NOT 以数据缺失话术作答);
    # 不设补全问句(迫使 retrieve/generate 不推进),判定只看当前问句与 history 无关
    if is_dialogue_reply(question):
        note_dialogue_passthrough(state.get("trace_id"))
        return {
            "end_reason": END_NO_DATA,
            "error": CHITCHAT_REPLIES[reply_family(question)],
            "fallback_type": FALLBACK_CHITCHAT,
            # 直通计数随 trace 下发(复用 QueryOut.stats 既有通道,零新采集)
            "stats": {"dialogue_reply_passthrough": 1},
        }
    history = state.get("history", [])[-MAX_HISTORY:]
    history_summary = (state.get("history_summary") or "").strip()
    summary_text = f"更早轮次概要：\n{history_summary}\n\n" if history_summary else ""
    last_clarification = (state.get("last_clarification") or "").strip()
    if history:
        system = UNDERSTAND_MULTI_SYSTEM
        history_text = "\n".join(f"第{i + 1}轮：{q}" for i, q in enumerate(history))
        clarify_text = f"\n上一轮澄清问句：{last_clarification}" if last_clarification else ""
        prompt = (
            f"{summary_text}历史问题：\n{history_text}{clarify_text}\n\n"
            f"当前问题：{question}\n\n补全后的完整问题："
        )
    elif history_summary:
        system = UNDERSTAND_MULTI_SYSTEM
        prompt = f"{summary_text}当前问题：{question}\n\n补全后的完整问题："
    else:
        system = UNDERSTAND_SINGLE_SYSTEM
        prompt = f"用户问题：{question}\n请输出改写后的清晰问题（一行）。"
    rewritten = await deps.get_llm().chat(
        system,
        prompt,
        temperature=0.1,
        task="UNDERSTAND",
        trace_id=state.get("trace_id"),
        tenant_key=state.get("tenant_key"),
    )
    # LLM 返回空时使用原问句。
    return {"resolved_question": rewritten.strip() or question}

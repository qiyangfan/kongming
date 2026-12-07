"""本轮生效问句的选择(单轮原问 / 多轮指代消解产物)。"""

from kongming_agent.graph.state import AgentState


def has_session_context(state: AgentState) -> bool:
    """本轮是否带会话上下文(多轮才用指代消解后的问句)。"""
    return bool(state.get("history") or state.get("history_summary"))


def effective_question(state: AgentState) -> str:
    """本轮生效问句:多轮用指代消解产物,单轮用原问句。

    单轮改写会丢锚点(检索侧已按此处理);意图路由、子查询、文档作答与融合
    答案必须同口径,否则检索面与作答面用不同问句。
    """
    if not has_session_context(state):
        return state["question"]  # pyright: ignore[reportTypedDictNotRequiredAccess]
    return state.get("resolved_question") or state["question"]  # pyright: ignore[reportTypedDictNotRequiredAccess]


def answer_question_with_hint(state: AgentState) -> tuple[str, str]:
    """文档/融合作答的(问句, 内部意图提示)。

    单轮检索按原问召回(改写会丢锚点),作答提示必须同口径:问句用原问,改写
    产物只作「仅供理解」提示;多轮则直接用指代消解后的问句作答。
    """
    raw = state["question"]  # pyright: ignore[reportTypedDictNotRequiredAccess]
    resolved = state.get("resolved_question")
    if state.get("has_attachments"):
        # 图片问答用原问:改写会把图片描述段压掉
        return raw, ""
    if has_session_context(state):
        return (resolved or raw), ""
    if resolved and resolved != raw:
        hint = f"本轮完整意图(内部改写,仅供理解,回答措辞以用户原始问题为准):{resolved}"
        return raw, hint
    return raw, ""

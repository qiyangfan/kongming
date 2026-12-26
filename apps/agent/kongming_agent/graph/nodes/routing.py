"""召回后路由:意图词表与附件规则的表驱动判定。"""

from collections.abc import Callable
from dataclasses import dataclass

from kongming_agent.graph.intent_words import (
    is_knowledge_intent,
    is_sql_intent,
    is_strong_doc_intent,
)
from kongming_agent.graph.question import effective_question
from kongming_agent.graph.state import (
    INTENT_DATA,
    INTENT_FUSED,
    INTENT_KNOWLEDGE,
    AgentState,
)


def _doc_capable_fallback(state: AgentState, question: str) -> bool:
    """数据意图可退文档答的公共条件:有文档线索、无表结构、无显式 SQL 意图。"""
    return (
        bool(state.get("doc_hints"))
        and not (state.get("schema_hint") or "").strip()
        and (not is_sql_intent(question))
    )


# 谓词:匹配该规则的前提(state/问句/意图);决策:返回路由名
_RouteWhen = Callable[[AgentState, str, str | None], bool]
_RouteDecide = Callable[[AgentState, str], str]


@dataclass(frozen=True)
class _RouteRule:
    """单条路由规则:谓词首中即按决策分流。"""

    match: _RouteWhen
    resolve: _RouteDecide


def _route_fused(state: AgentState, question: str, intent: str | None) -> bool:
    """融合意图:带文档线索的知识型融合问句退化为文档答(无表结构时)。"""
    return intent == INTENT_FUSED and bool(
        state.get("doc_hints")
        and is_knowledge_intent(question)
        and _doc_capable_fallback(state, question)
    )


def _route_knowledge(state: AgentState, _question: str, intent: str | None) -> bool:
    """知识意图:有文档线索即文档答。"""
    return intent == INTENT_KNOWLEDGE and bool(state.get("doc_hints"))


def _route_data_attachments(state: AgentState, question: str, intent: str | None) -> bool:
    """数据意图+附件且无 SQL 强意图:按图片问答处理(意图判定看不到图片内容)。"""
    return (
        intent == INTENT_DATA and bool(state.get("has_attachments")) and not is_sql_intent(question)
    )


def _route_data_doc_fallback(state: AgentState, question: str, intent: str | None) -> bool:
    """数据意图且文档可兜底:数据源无可用表结构时文档命中是唯一可答依据。"""
    return intent == INTENT_DATA and _doc_capable_fallback(state, question)


def _route_no_intent_doc(state: AgentState, question: str, intent: str | None) -> bool:
    """意图判断不可用:按词表分流,有历史且非强文档意图仍走 SQL 生成。"""
    return (
        intent is None
        and bool(state.get("doc_hints"))
        and is_knowledge_intent(question)
        and not (state.get("history") and not is_strong_doc_intent(question))
    )


def _route_no_intent_attachments(state: AgentState, question: str, intent: str | None) -> bool:
    """意图判断不可用:有附件且无 SQL 强意图按文档答。"""
    return intent is None and bool(state.get("has_attachments")) and not is_sql_intent(question)


_RULES: tuple[_RouteRule, ...] = (
    # 融合意图:无表结构时 SQL 侧没有可生成对象;带文档线索的知识型
    # 融合问句退化为文档答,避免被数据面 NO_DATA 吞掉。
    _RouteRule(match=_route_fused, resolve=lambda s, _q: "doc_answer"),
    # 知识意图:有文档线索即文档答。
    _RouteRule(match=_route_knowledge, resolve=lambda s, _q: "doc_answer"),
    # 意图判定看不到图片内容;有附件且无 SQL 强意图时按图片问答处理。
    _RouteRule(match=_route_data_attachments, resolve=lambda s, _q: "doc_answer"),
    # 数据源没有可用表结构时没有可生成的 SQL;文档命中是唯一可答依据。
    # 显式 SQL 意图仍走 generate,保持原有 NO_DATA 收口。
    _RouteRule(match=_route_data_doc_fallback, resolve=lambda s, _q: "doc_answer"),
    # 意图判断不可用时，按原有规则词表分流。
    _RouteRule(match=_route_no_intent_doc, resolve=lambda s, _q: "doc_answer"),
    # 意图判断不可用:有附件且无 SQL 强意图按文档答。
    _RouteRule(match=_route_no_intent_attachments, resolve=lambda s, _q: "doc_answer"),
)


def route_after_retrieve(state: AgentState) -> str:
    """融合和数据意图走 SQL 生成，知识意图有文档时直接回答；无意图时按词表与附件规则回退。"""
    question = effective_question(state)
    intent = state.get("intent")
    for rule in _RULES:
        if rule.match(state, question, intent):
            return rule.resolve(state, question)
    # 兜底:无附件的数据问题/其他未命中情形一律走 SQL 生成。
    return "generate"

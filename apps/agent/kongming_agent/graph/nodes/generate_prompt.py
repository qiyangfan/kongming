"""generate 节点的 user 提示词装配:分段优先级与渲染布局。"""

from kongming_agent.graph.budget import Segment, converge
from kongming_agent.graph.prompts import SQL_GEN_SYSTEM

# 装配预算分段优先级(0=不可切;小者先裁)。schema/history 殿后(无表结构
# = 无 SQL 可生成);relations/metric 先行(与表结构信息部分冗余)
_PRI_RELATIONS = 1
_PRI_METRIC = 2
_PRI_MEMORY = 3
_PRI_SKILL_TERMS = 4
_PRI_SKILL_EXAMPLES = 5
_PRI_HISTORY_SQL = 6
_PRI_GRAPH = 6
_PRI_SCHEMA = 7
_PRI_SESSION_SUMMARY = 8


def _seg(texts: dict[str, str], key: str, prefix: str, suffix: str = "") -> str:
    """取段文本并按模板包裹;空段返回空串(不改变装配格式)。"""
    value = texts.get(key) or ""
    return f"{prefix}{value}{suffix}" if value else ""


def _render_user(question: str, texts: dict[str, str]) -> str:
    """按固定分段布局渲染 user 文本(空段不留痕迹)。"""
    memory_part = _seg(texts, "memory", "", "\n\n")
    summary_part = _seg(texts, "session_summary", "更早轮次概要：\n", "\n\n")
    graph_part = _seg(texts, "graph", "\n\n结构事实：\n")
    semantic = "\n\n".join(
        filter(
            None,
            (
                _seg(texts, "relations", "表关系参考：\n"),
                _seg(texts, "metric", "指标口径参考：\n"),
            ),
        )
    )
    skill = "\n\n".join(
        filter(
            None,
            (
                _seg(texts, "skill_terms", "业务术语参考：\n"),
                _seg(texts, "skill_examples", "问法示例：\n"),
            ),
        )
    )
    semantic_part = f"\n\n{semantic}" if semantic else ""
    skill_part = f"\n\n{skill}" if skill else ""
    history_part = _seg(texts, "history_sql", "\n\n参考历史成功 SQL：\n")
    return (
        f"问题：{question}\n\n{memory_part}{summary_part}可用表结构：\n"
        f"{texts.get('schema_hint') or ''}{graph_part}{semantic_part}{skill_part}{history_part}"
        f"{texts.get('selfheal') or ''}\n\n生成 SQL："
    )


def assemble_generate_user_prompt(
    *,
    question: str,
    memory_hint: str,
    schema_hint: str,
    relations_hint: str,
    metric_hints: str,
    skill_terms: str,
    skill_examples: str,
    history_sql: str,
    extra: str,
    budget_tokens: int,
    graph_hint: str = "",
    history_summary: str = "",
) -> tuple[str, dict[str, int], int]:
    """generate 的 user 提示八段装配 + 预算收敛(纯函数,可单测)。

    预算内:输出与既有装配逻辑逐字一致(锚);超限:按优先级从尾部收敛
    (schema/history 首位豁免);不可切段(纪律段 system/问句/selfheal 喂回)
    本身超预算 → PromptBudgetExceeded。返回 (user 文本, 裁切记录, 估算 tokens)。
    """
    segments = [
        # 纪律段(system)参与预算估算但不在 user 文本内;不可切
        Segment("system", SQL_GEN_SYSTEM),
        Segment("question", f"问题：{question}"),
        Segment("memory", memory_hint, priority=_PRI_MEMORY),
        Segment("session_summary", history_summary, priority=_PRI_SESSION_SUMMARY, lines=True),
        Segment("schema_hint", schema_hint, priority=_PRI_SCHEMA, lines=True, keep_head=1),
        Segment("graph", graph_hint, priority=_PRI_GRAPH, lines=True),
        Segment("relations", relations_hint, priority=_PRI_RELATIONS),
        Segment("metric", metric_hints, priority=_PRI_METRIC),
        Segment("skill_terms", skill_terms, priority=_PRI_SKILL_TERMS, lines=True),
        # 示例段首行=禁令前缀(fewshot SQL 仅文本不执行),必须保留
        Segment(
            "skill_examples", skill_examples, priority=_PRI_SKILL_EXAMPLES, lines=True, keep_head=1
        ),
        Segment("history_sql", history_sql, priority=_PRI_HISTORY_SQL, lines=True, keep_head=1),
        # selfheal 喂回与哨兵引导:自愈语义属正确性,收敛后仍完整
        Segment("selfheal", extra),
    ]
    result = converge(segments, budget_tokens)
    texts = {s.key: s.text for s in result.segments}
    return _render_user(question, texts), result.cut, result.estimated_tokens


def legacy_generate_user_prompt(
    *,
    question: str,
    memory_hint: str,
    schema_hint: str,
    relations_hint: str,
    metric_hints: str,
    skill_terms: str,
    skill_examples: str,
    history_sql: str,
    extra: str,
    graph_hint: str = "",
    history_summary: str = "",
) -> str:
    """按原有分段布局组装用户提示词;预算充足时与预算收敛版逐字一致(测试锚)。"""
    texts = {
        "memory": memory_hint,
        "session_summary": history_summary,
        "schema_hint": schema_hint,
        "graph": graph_hint,
        "relations": relations_hint,
        "metric": metric_hints,
        "skill_terms": skill_terms,
        "skill_examples": skill_examples,
        "history_sql": history_sql,
        "selfheal": extra,
    }
    return _render_user(question, texts)

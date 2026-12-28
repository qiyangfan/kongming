"""summarize 模型上下文装配:结果接地段 + 表说明段 + 槽位清单 + 人设段。

只处理提示词文本拼装,不读库不调模型;表说明段抽取规则与召回形态同口径。
"""

import re
from collections.abc import Sequence

from kongming_agent.graph import slots
from kongming_agent.graph.budget import Segment, converge
from kongming_agent.graph.state import AgentState

# 召回形态表头行 `schema.table(别名)(列…) -- 表说明`;示例行与内省回退形态不注入
_HINT_HEADER_RE = re.compile(r"^[A-Za-z_]\w*\.[A-Za-z_]\w*\(")


def table_hint_lines(schema_hint: str) -> str:
    """取 schema_hint 的召回形态表头行(含业务称谓别名与表说明)。"""
    return "\n".join(ln for ln in schema_hint.splitlines() if _HINT_HEADER_RE.match(ln))


def scalar_summary(
    state: AgentState, question: str, columns: list[str], rows: list[list[object]]
) -> str | None:
    """单行单列数值的确定性作答;非该形态返回 None(门单源在 finalize_pipeline)。"""
    from kongming_agent.graph.finalize_pipeline import scalar_gate

    return scalar_gate(
        columns=columns,
        rows=rows,
        question=question,
        unit_question=str(state.get("question") or ""),
        aggregate_sql=str(state.get("generated_sql") or ""),
        node="summarize",
    )


def render_data_preview(columns: object, rows_total: int, stats: object, rows_head: object) -> str:
    """数据结果接地段单源(summarize 与融合答两通道共用;中文 prompt 全角冒号律)。

    两通道曾各写一份且标点漂移(半角/全角),一处改格式另一处漏改即作答
    接地形态分叉;改此处即两通道同变。"""
    return f"列：{columns}\n总行数：{rows_total}\n本地统计：{stats}\n前5行：{rows_head}"


def _summarize_segments(
    *,
    question: str,
    original_question: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[object]],
    stats: dict[str, object],
    schema_hint: str,
    registry: slots.SlotRegistry,
    skill_persona: str,
) -> list[Segment]:
    """模型上下文分段装配:core/槽位清单不可切,表说明与人设可切。"""
    data_preview = render_data_preview(columns, len(rows), stats, rows[:5])
    original = original_question.strip() or question
    intro = f"用户原始问题：{original}\n"
    if question.strip() and question.strip() != original:
        intro += f"本轮完整意图（内部改写，仅供理解，回答措辞以用户原始问题为准）：{question}\n"
    core = f"{intro}结果：\n{data_preview}"
    segments: list[Segment] = [
        Segment(key="core", text=core, priority=0),
        Segment(key="slots", text=f"\n\n{registry.prompt_block()}", priority=0),
    ]
    table_hint = table_hint_lines(schema_hint)
    if table_hint:
        segments.append(
            Segment(
                key="table_hints",
                text=f"\n所涉表(表名(业务称谓别名) 列 -- 表说明)：\n{table_hint}",
                priority=1,
                lines=True,
                keep_head=2,
            )
        )
    if skill_persona.strip():
        segments.append(
            Segment(
                key="persona",
                text=f"\n回答风格与禁令(仅风格,不得臆测编表或放宽只读约束)：\n{skill_persona.strip()}",
                priority=2,
            )
        )
    segments.append(Segment(key="suffix", text="\n\n生成 JSON：", priority=0))
    return segments


def summarize_context(
    *,
    question: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[object]],
    stats: dict[str, object],
    schema_hint: str,
    registry: slots.SlotRegistry,
    skill_persona: str,
    original_question: str = "",
    budget_tokens: int | None = None,
) -> tuple[str, dict[str, int], int]:
    """summarize 的模型上下文:结果接地 + 表说明 + 槽位清单 + 人设。

    budget_tokens 给定时按预算收敛:结果接地/问句/槽位清单不可切(结论的
    数据与引用依据),表说明与人设段可切(先人设后台说明);裁剪随 trace
    下发(可观测,不静默降质)。返回 (context, cut, estimated_tokens)。"""
    segments = _summarize_segments(
        question=question,
        original_question=original_question,
        columns=columns,
        rows=rows,
        stats=stats,
        schema_hint=schema_hint,
        registry=registry,
        skill_persona=skill_persona,
    )
    if budget_tokens:
        result = converge(segments, budget_tokens)
        return (
            "".join(seg.text for seg in result.segments if seg.text),
            dict(result.cut),
            result.estimated_tokens,
        )
    return (
        "".join(seg.text for seg in segments if seg.text),
        {},
        sum(len(seg.text) for seg in segments if seg.text),
    )

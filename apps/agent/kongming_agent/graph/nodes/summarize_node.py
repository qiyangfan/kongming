"""结构化洞察节点:本地确定性统计 + LLM 总结 + 槽位契约渲染。"""

import logging
import re
from dataclasses import dataclass
from typing import cast

from kongming_agent import deps, numeric, sqlattribution
from kongming_agent.graph import slots
from kongming_agent.graph.budget import PromptBudgetExceeded
from kongming_agent.graph.nodes.sqlgen import question_of
from kongming_agent.graph.prompts import SUMMARIZE_SYSTEM
from kongming_agent.graph.state import AgentState
from kongming_agent.graph.streams import emit_event
from kongming_agent.graph.summary_context import scalar_summary, summarize_context
from kongming_agent.llm import LlmError, prompt_budget_of
from kongming_agent.llm_json import json_object
from kongming_agent.schemagraph import column_comments, state_graph

log = logging.getLogger(__name__)

# 标识列名信号与期间词:与 api 侧 图表列角色画像同规则(跨进程各自落地的
# 纯值面小规则,注释互引防漂移;num 后缀刻意不入——order_num 类计数量是度量)
_STAT_ID_NAME = re.compile(r"(?:^|_)(?:id|no|code)$|^id_")
_STAT_PERIOD_NAMES = {"year", "quarter", "month", "week", "day"}


def _is_stat_worthy(col: str, values: list[int | float]) -> bool:
    """列是否具备统计度量资格:标识/期间名称信号,或整数稠密序列
    (起点 0/1、连续、1<去重数≤16、上界≤64)的列无统计语义,不产出
    max/min/avg——内部 id 不进统计、不喂 LLM、不上前端徽标。"""
    lowered = col.lower()
    if _STAT_ID_NAME.search(lowered) or lowered in _STAT_PERIOD_NAMES:
        return False
    ints = [v for v in values if isinstance(v, int)]
    if ints and len(ints) == len(values):
        distinct = set(ints)
        lo, hi = min(ints), max(ints)
        if 1 < len(distinct) <= 16 and lo in (0, 1) and hi <= 64 and hi - lo + 1 == len(distinct):
            return False
    return True


def _schema_column_labels(state: AgentState) -> dict[str, str]:
    """取本轮结构化图的列注释,供总结选择问句关注的可读列。"""
    graph = state_graph(state.get("schema_graph"))
    return column_comments(graph) if graph is not None else {}


def compute_stats(columns: list[str], rows: list[list[object]]) -> dict[str, object]:
    """本地确定性统计:行数 + 具备度量资格的数值列 max/min/avg(显式排除 bool;
    标识/期间列经 _is_stat_worthy 排除)。
    末两行环比/末值占比等派生量在时间列启发式成功时并入;失败不产出。"""
    stats: dict[str, object] = {"rows": len(rows)}
    if not columns or not rows:
        return stats
    for ci, col in enumerate(columns):
        values: list[int | float] = []
        for row in rows:
            if ci >= len(row):
                continue
            v = row[ci]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                values.append(v)
        if values and _is_stat_worthy(col, values):
            stats[f"{col}_max"] = max(values)
            stats[f"{col}_min"] = min(values)
            stats[f"{col}_avg"] = round(sum(values) / len(values), 2)
    derived = numeric.precompute_derived_stats(columns, rows)
    for key, val in derived.items():
        # 不覆盖已有 max/min/avg 语义;派生键独立命名(delta_pct/share_pct)
        stats.setdefault(key, val)
    return stats


def parse_summary_json(raw: str) -> dict[str, object]:
    """解析 LLM 返回的 JSON(容错:剥 markdown 标记、取首尾花括号子串);失败返回空 dict。"""
    parsed = json_object(raw)
    return parsed if parsed is not None else {}


def _normalize_insights(raw: object) -> list[dict[str, str]]:
    """LLM 产出的 insights 结构防御:只收 {type: str, text: str} 项。"""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for item in cast("list[object]", raw):
        # isinstance 收窄产物键型仍 Unknown,守卫后 cast 再用(判定序不变)
        typed = cast("dict[str, object]", item) if isinstance(item, dict) else None
        if typed is not None and isinstance(typed.get("text"), str):
            out.append({"type": str(typed.get("type", "")), "text": cast("str", typed["text"])})
    return out


async def _summarize_llm(state: AgentState, context: str) -> tuple[str, list[dict[str, str]]]:
    """调用总结模型并解析 JSON;失败降级为空稿(由契约兜底接管)。"""
    try:
        raw = await deps.get_llm().chat(
            SUMMARIZE_SYSTEM,
            context,
            task="SUMMARIZE",
            trace_id=state.get("trace_id"),
            tenant_key=state.get("tenant_key"),
        )
    except LlmError:
        log.warning("summarize LLM 调用失败,降级确定性兜底", exc_info=True)
        return "", []
    parsed = parse_summary_json(raw)
    return str(parsed.get("summary", "")).strip(), _normalize_insights(parsed.get("insights", []))


@dataclass(frozen=True)
class _SummaryFocus:
    labels: dict[str, str]
    question: str
    index: int | None


def _summary_focus(
    state: AgentState, question: str, columns: list[str], rows: list[list[object]]
) -> _SummaryFocus:
    """汇总总结焦点所需的列注释、合并问句与命中列。"""
    labels = _schema_column_labels(state)
    focus_question = f"{state.get('question') or ''} {question}".strip()
    return _SummaryFocus(
        labels=labels,
        question=focus_question,
        index=slots.focus_label_index(columns, rows, focus_question, labels),
    )


def _summarize_registry_context(
    state: AgentState,
    question: str,
    columns: list[str],
    rows: list[list[object]],
    stats: dict[str, object],
    focus: _SummaryFocus,
) -> tuple[slots.SlotRegistry, str | None]:
    """槽位注册表与带预算上下文的一次装配(context=None=预算降级走轮廓)。"""
    registry = slots.build_registry(
        question=question,
        columns=columns,
        rows=rows,
        stats=stats,
        compute_slots=state.get("compute_slots") or {},
        aliases=slots.parse_schema_aliases(state.get("schema_hint") or ""),
        column_labels=focus.labels,
        label_question=focus.question,
        label_index=focus.index,
    )
    context, _ = _budgeted_context(state, question, columns, rows, stats, registry, focus)
    return registry, context


def _budgeted_context(
    state: AgentState,
    question: str,
    columns: list[str],
    rows: list[list[object]],
    stats: dict[str, object],
    registry: slots.SlotRegistry,
    focus: _SummaryFocus,
) -> tuple[str | None, dict[str, int]]:
    """带预算的模型上下文装配:LLM 未接线或预算超限(不可切段仍超)返回
    None 走确定性兜底;裁剪随 trace 下发(与 doc/fused 同款,不静默降质)。"""
    try:
        llm = deps.get_llm()
    except LlmError:
        return None, {}
    budget = prompt_budget_of(llm, "SUMMARIZE")
    try:
        context, cut, estimated = summarize_context(
            question=question,
            original_question=str(state.get("question") or ""),
            columns=columns,
            rows=rows,
            stats=stats,
            schema_hint=state.get("schema_hint") or "",
            registry=registry,
            skill_persona=state.get("skill_persona") or "",
            budget_tokens=budget,
        )
    except PromptBudgetExceeded:
        return None, {}
    if cut:
        emit_event(
            "trace",
            {
                "node": "summarize",
                "fields": {
                    "kind": "prompt_budget",
                    "budget_tokens": budget,
                    "estimated_tokens": estimated,
                    "cut": cut,
                },
            },
        )
    return context, cut


async def summarize(state: AgentState) -> dict[str, object]:
    execution = state.get("execution")
    if execution is None or not execution.rows:
        return {"summary": "查询无结果。", "insights": [], "stats": {}}
    stats = compute_stats(execution.columns, execution.rows)
    question = question_of(state)
    columns, rows = execution.columns, execution.rows
    # 标量结果(单行单列数值)答案唯一确定,服务端直接作答,不经模型复述
    scalar = scalar_summary(state, question, columns, rows)
    if scalar is not None:
        return {
            "summary": scalar,
            "insights": sqlattribution.insight_items(state.get("attribution_notes") or []),
            "stats": stats,
        }
    focus = _summary_focus(state, question, columns, rows)
    # 上下文接地:行数+本地确定性统计+前 5 行——数值结论以 stats 为准,
    # 消除「只喂前 5 行以偏概全」的信息根源(冒烟 olist 状态分布说错最大值)
    # 四生成通道中本通道最后接入装配预算:超预算(不可切段仍超)降级确定性轮廓
    registry, context = _summarize_registry_context(state, question, columns, rows, stats, focus)
    if context is None:
        slots.emit_contract_event(
            node="summarize",
            result=slots.ContractResult("", detail="prompt_budget"),
            tier="outline",
        )
        return {
            "summary": slots.outline_answer(
                columns=columns, rows=rows, stats=stats, label_index=focus.index
            ),
            "insights": sqlattribution.insight_items(state.get("attribution_notes") or []),
            "stats": stats,
        }
    summary, insights = await _summarize_llm(state, context)
    rendered, rendered_insights, worst = slots.apply_summary_contract(registry, summary, insights)
    if rendered and slots.summary_mentions_label(
        rendered, columns, rows, focus.index, focus.labels
    ):
        slots.emit_contract_event(
            node="summarize", result=slots.ContractResult(rendered), tier="slot_render"
        )
        if worst.violation is not None:
            # summary 合规、个别 insight 被丢弃:违约也要可观测
            slots.emit_contract_event(node="summarize", result=worst, tier="insight_dropped")
        return {
            "summary": rendered,
            "insights": [
                *rendered_insights,
                *sqlattribution.insight_items(state.get("attribution_notes") or []),
            ],
            "stats": stats,
        }
    if rendered:
        # 数字合规但没回答问句关注维度(如问城市却只报金额极值):改用确定性轮廓
        worst = slots.ContractResult("", detail="focus_label_omitted")
    # 违约/空稿:整段弃用,输出确定性轮廓(不剥句、不罗列 max/min/avg)
    elif worst.violation is None:
        worst = slots.ContractResult("", detail="empty_summary")
    slots.emit_contract_event(node="summarize", result=worst, tier="outline")
    return {
        "summary": slots.outline_answer(
            columns=columns, rows=rows, stats=stats, label_index=focus.index
        ),
        "insights": sqlattribution.insight_items(state.get("attribution_notes") or []),
        "stats": stats,
    }

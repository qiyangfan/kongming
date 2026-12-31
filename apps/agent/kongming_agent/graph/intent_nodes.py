"""三态意图路由(route_intent)与融合问答(fused_answer)。"""

import asyncio
import logging
import threading
from typing import cast

from kongming_agent import deps
from kongming_agent.graph import slots
from kongming_agent.graph.budget import PromptBudgetExceeded, Segment, converge
from kongming_agent.graph.citations import (
    build_citation_aliases,
    sanitize_citations,
    strip_negative_citations,
    surviving_markers,
)
from kongming_agent.graph.clarify_options import sanitize_clarify_options
from kongming_agent.graph.dialogue import CHITCHAT_SEMANTIC_REPLY
from kongming_agent.graph.doc_prompt import (
    FUSED_ANSWER_SYSTEM,
    INTENT_ROUTE_SYSTEM,
    source_line,
)
from kongming_agent.graph.nodes import parse_summary_json
from kongming_agent.graph.question import answer_question_with_hint, effective_question
from kongming_agent.graph.state import (
    DOC_HINT_LIMIT,
    END_NO_DATA,
    FALLBACK_CHITCHAT,
    FALLBACK_CLARIFY,
    INTENT_CHITCHAT,
    INTENT_DATA,
    INTENT_FUSED,
    INTENT_KNOWLEDGE,
    VALID_INTENTS,
    AgentState,
    ExecutionResult,
    fused_takes_over,
)
from kongming_agent.graph.streams import emit_event
from kongming_agent.llm import LlmError, prompt_budget_of
from kongming_agent.settings import Settings

log = logging.getLogger(__name__)

# 可观测计数(复语直通 snapshot_stats 同款形态;零新采集通道):
# 路由回退(LLM 失败/超时/低置信)、语义闲聊命中与融合兜底(生成失败回退纯数据答)
_intent_lock = threading.Lock()
_intent_stats = {
    "intent_route_fallback_total": 0,
    "fused_answer_fallback_total": 0,
    "chitchat_semantic_total": 0,
}


def snapshot_intent_route_stats() -> dict[str, int]:
    """回退/兜底计数快照(可观测:prompt 调优与阈值调整依据)。"""
    with _intent_lock:
        return dict(_intent_stats)


# data 意图的「指标已明确」信号:命中即按全量默认口径作答,歧义判定不可信
_CLARIFY_METRIC_SIGNALS = (
    "多少",
    "几个",
    "几笔",
    "几次",
    "几部",
    "几名",
    "几家",
    "几条",
    "数量",
    "总数",
    "个数",
    "笔数",
    "次数",
    "条数",
    "部数",
    "人数",
    "平均",
    "合计",
    "总计",
    "总和",
    "最大",
    "最小",
    "排名",
    "统计",
    "汇总",
    "占比",
    "比例",
    "金额",
    "总额",
    # 具体标识符是单一取值请求,不是缺少口径的统计问题;实测「券码编号」
    # 被误判歧义后反问年份/租户,而文档已给出唯一编号。
    "编号",
)
# 开放表述(看情况/分析趋势)保留澄清:此时缺的是口径而非指标词
_CLARIFY_OPEN_SIGNALS = ("情况", "看看", "看一下", "分析", "怎么样", "如何", "表现", "趋势")
_INTENT_ROUTE_MAX_OUTPUT_TOKENS = 1200
_INTENT_ROUTE_MAX_SUBQUERIES = 3


def clarify_suppressed(question: str, intent: str) -> bool:
    """data 意图且问句已含明确统计指标时,抑制模型判定的歧义澄清早退。

    总数/数量/平均这类聚合在全量口径上是合理默认,反问只会打断作答;
    仅当问句是开放表述(看看/情况/分析)时保留澄清。
    """
    if intent != INTENT_DATA:
        return False
    if any(token in question for token in _CLARIFY_OPEN_SIGNALS):
        return False
    return any(token in question for token in _CLARIFY_METRIC_SIGNALS)


def _normalized_route_strings(
    raw: object,
    *,
    limit: int,
    max_length: int | None = None,
) -> tuple[str, ...]:
    """把路由数组收敛为去空白、去重且有长度上限的字符串项。"""
    if not isinstance(raw, list):
        return ()
    values: list[str] = []
    for item in cast("list[object]", raw):
        if not isinstance(item, str):
            continue
        value = item.strip()
        if not value or (max_length is not None and len(value) > max_length) or value in values:
            continue
        values.append(value)
        if len(values) == limit:
            break
    return tuple(values)


def parse_intent_route(
    raw: str,
) -> tuple[str, float, str, bool, str, tuple[str, ...], tuple[str, ...]] | None:
    """路由 LLM 输出解析(纯函数):JSON {intent, ambiguous, clarify_question,
    confidence, reason, subqueries, clarify_options}。intent 越域 / 置信缺失或不可解析 /
    置信越界 [0,1] → None(调用方回退词表);ambiguous 无澄清问句时收
    false(fail-open,不可执行的判定不放行)。subqueries 仅知识/融合态保留,
    去空白、去重、滤非字符串后上限 3 条;clarify_options 仅保留 2–4 条
    不超 240 字的完整选项,畸形形态收空。"""
    parsed = parse_summary_json(raw)
    intent = str(parsed.get("intent", "")).strip().lower()
    if intent not in VALID_INTENTS:
        return None
    try:
        confidence = float(cast("float", parsed.get("confidence")))
    except (TypeError, ValueError):
        return None
    if not 0.0 <= confidence <= 1.0:
        return None
    ambiguous = parsed.get("ambiguous") is True
    clarify_raw = parsed.get("clarify_question")
    clarify = clarify_raw.strip() if isinstance(clarify_raw, str) else ""
    if ambiguous and not clarify:
        ambiguous = False
    raw_subs = parsed.get("subqueries")
    subqueries = (
        _normalized_route_strings(raw_subs, limit=_INTENT_ROUTE_MAX_SUBQUERIES)
        if intent in (INTENT_KNOWLEDGE, INTENT_FUSED)
        else ()
    )
    raw_options = parsed.get("clarify_options")
    options = tuple(sanitize_clarify_options(raw_options)) if ambiguous else ()
    return (
        intent,
        confidence,
        str(parsed.get("reason", "")).strip(),
        ambiguous,
        clarify,
        subqueries,
        options,
    )


def _emit_route_trace(trace_id: str | None, **fields: object) -> None:
    """route_intent 的 trace 下发单点:五分支共用 node/kind 口径,字段随分支携带
    (新增字段只改调用点,不再复制字面 dict)。"""
    emit_event(
        "trace",
        {"node": "route_intent", "fields": {"kind": "intent_route", **fields}},
    )


async def route_intent(state: AgentState) -> dict[str, object]:
    """检索前判定问句意图；失败或置信度不足时回退到规则词表。

    回退时不写 intent，沿用原有分流规则；意图误判只影响答法，不触发数据操作。
    同一次调用收口两个兜底出口:闲聊(词表漏网的零取数意图输入)与澄清
    (高置信歧义,上一轮已澄清则硬门防循环)——两者均早退,零检索零生成零执行。
    """
    question = effective_question(state)
    settings = Settings()
    parsed: tuple[str, float, str, bool, str, tuple[str, ...], tuple[str, ...]] | None = None
    try:
        raw = await asyncio.wait_for(
            deps.get_llm().chat(
                INTENT_ROUTE_SYSTEM,
                f"用户问题:{question}\n\n输出 JSON:",
                temperature=0.1,
                max_tokens=_INTENT_ROUTE_MAX_OUTPUT_TOKENS,
                task="INTENT_ROUTE",  # 任务路由:小模型档(multi-model-routing,缺省主模型)
                trace_id=state.get("trace_id"),
                tenant_key=state.get("tenant_key"),
            ),
            timeout=settings.intent_route_timeout_sec,
        )
        parsed = parse_intent_route(raw)
    except (LlmError, TimeoutError):
        parsed = None
    if parsed is None or parsed[1] < settings.intent_route_min_confidence:
        with _intent_lock:
            _intent_stats["intent_route_fallback_total"] += 1
        _emit_route_trace(
            state.get("trace_id"),
            source="fallback",
            reason="llm_low_confidence" if parsed is not None else "llm_failed",
        )
        return {}
    intent, confidence, reason, ambiguous, clarify, subqueries, options = parsed
    # 闲聊兜底(spec「闲聊语义兜底判定」):判定口径=完全无取数意图;
    # 冲突时闲聊优先于澄清(无取数意图的输入无从澄清口径)
    if intent == INTENT_CHITCHAT:
        with _intent_lock:
            _intent_stats["chitchat_semantic_total"] += 1
        _emit_route_trace(
            state.get("trace_id"),
            source="llm",
            intent=INTENT_CHITCHAT,
            confidence=confidence,
        )
        return {
            "end_reason": END_NO_DATA,
            "error": CHITCHAT_SEMANTIC_REPLY,
            "fallback_type": FALLBACK_CHITCHAT,
        }
    # 澄清早退(spec「歧义问句澄清引导」):高置信歧义且上一轮非澄清轮
    # (防循环硬门,确定性规则不依赖模型自觉);fail-open 路径在上方回退分支。
    # 指标词明确的 data 问句按全量默认口径作答;文档规则类并列问句先检索,
    # 由资料正文类别作答,均不早退。
    if ambiguous and clarify_suppressed(question, intent):
        _emit_route_trace(
            state.get("trace_id"),
            source="llm",
            decision="clarify_suppressed",
            confidence=confidence,
        )
    elif ambiguous and state.get("last_fallback") != FALLBACK_CLARIFY:
        _emit_route_trace(
            state.get("trace_id"),
            source="llm",
            decision="clarify",
            confidence=confidence,
        )
        return {
            "end_reason": END_NO_DATA,
            "error": clarify,
            "fallback_type": FALLBACK_CLARIFY,
            "clarify_options": list(options),
        }
    _emit_route_trace(
        state.get("trace_id"),
        source="llm",
        intent=intent,
        confidence=confidence,
        reason=reason,
    )
    out: dict[str, object] = {
        "intent": intent,
        "intent_source": "llm",
        "intent_confidence": confidence,
        "intent_reason": reason,
    }
    if subqueries:
        out["doc_subqueries"] = list(subqueries)
    return out


def _note_fused_fallback(trace_id: str | None, reason: str) -> None:
    """融合兜底入账 + trace 下发(可观测;回退纯数据答是 spec 契约非故障)。"""
    with _intent_lock:
        _intent_stats["fused_answer_fallback_total"] += 1
    emit_event(
        "trace",
        {"node": "fused_answer", "fields": {"kind": "fused_answer_fallback", "reason": reason}},
    )
    log.info("fused_answer 回退纯数据答 trace_id=%s reason=%s", trace_id, reason)


async def _fused_llm_answer(
    state: AgentState,
    *,
    question: str,
    hint: str,
    stats: dict[str, object],
    parts: list[str],
    registry_block: str,
) -> tuple[str, list[int]] | None:
    """融合正文出站:预算收敛 + LLM 调用;任一失败回退纯数据答(返回 None)。

    预算不可切段(问句+结果面+槽位契约块)本身超预算时同样回退——结果面不丢是
    融合道契约,不静默降质。成功时回传(正文, 实际下发文档块下标):被裁掉的块
    不得进入净化合法键集与槽位契约的原文集。
    """
    execution = cast("ExecutionResult", state.get("execution"))
    trace_id = state.get("trace_id")
    try:
        llm = deps.get_llm()
    except LlmError:
        _note_fused_fallback(trace_id, "llm_failed")
        return None
    budget = prompt_budget_of(llm, "FUSED_ANSWER")
    try:
        user, cut, estimated = _fused_user(
            question,
            execution,
            stats,
            parts,
            hint,
            registry_block=registry_block,
            budget_tokens=budget,
        )
    except PromptBudgetExceeded:
        _note_fused_fallback(trace_id, "prompt_budget")
        return None
    if cut:
        emit_event(
            "trace",
            {
                "node": "fused_answer",
                "fields": {
                    "kind": "prompt_budget",
                    "budget_tokens": budget,
                    "estimated_tokens": estimated,
                    "cut": cut,
                },
            },
        )
    kept = [i for i in range(len(parts)) if f"doc{i}" not in cut]
    try:
        return await llm.chat(
            FUSED_ANSWER_SYSTEM,
            user,
            temperature=0.1,
            task="FUSED_ANSWER",
            trace_id=trace_id,
            tenant_key=state.get("tenant_key"),
        ), kept
    except LlmError:
        _note_fused_fallback(trace_id, "llm_failed")
        return None


async def fused_answer(state: AgentState) -> dict[str, object]:
    """融合问答节点(summarize 后条件进入):SQL 通道 SUCCESS 且文档命中
    且结果非空时联合作答——正文=数据结论(接地结果面,数值纪律同审计)
    + 口径解释(【引用键】,净化与 sources 投影同机制,合法键=本节点下发
    父块集);融合正文即洞察位正文(insights 清空,design Open Question 裁定)。
    与 doc_answer 的 LlmError 上抛语义刻意不同:此处数据答已就绪,spec 明文
    「生成失败回退纯数据答正文(结果面不丢)」——上抛反而丢掉完整结果面。"""
    execution = state.get("execution")
    doc_hints = state.get("doc_hints") or []
    # 前置复核(_after_summarize 已拦,此处兜底防直调/拓扑改动漏网;判据
    # 单源=state.fused_takes_over,与条件边/流式抑制三处共用)。execution
    # 局部再收窄:谓词对类型检查不透明,后续 data_preview/审计直接解引用
    if not fused_takes_over(state) or execution is None:
        return {}
    question, hint = answer_question_with_hint(state)
    stats = state.get("stats") or {}
    parts = _fused_doc_parts(doc_hints)
    registry = slots.build_registry(
        question=question,
        columns=execution.columns,
        rows=execution.rows,
        stats=stats,
        compute_slots=state.get("compute_slots") or {},
        aliases=slots.parse_schema_aliases(state.get("schema_hint") or ""),
    )
    outcome = await _fused_llm_answer(
        state,
        question=question,
        hint=hint,
        stats=stats,
        parts=parts,
        registry_block=registry.prompt_block(),
    )
    if outcome is None:
        return {}
    summary, kept = outcome
    # 净化、槽位契约与 sources 投影只认实际下发的块:被预算裁掉的块模型没见过,
    # 引用它即幽灵来源
    injected = [doc_hints[i] for i in kept]
    injected_parts = [parts[i] for i in kept]
    summary = summary.strip()
    if not summary:
        # 空稿同兜底:数据答已在,不伪造融合内容
        _note_fused_fallback(state.get("trace_id"), "empty_answer")
        return {}
    summary, by_key = _sanitize_fused(summary, injected)
    # 槽位契约(与数据态同一实现):数据数字经槽位渲染;引用文档的数字须为
    # 下发原文的逐字片段。违约整段弃用,保留 summarize 的纯数据答
    checked = slots.apply_contract(summary, registry, doc_parts=injected_parts)
    slots.emit_contract_event(
        node="fused_answer",
        result=checked,
        tier="fused_render" if checked.violation is None else "fused_fallback",
    )
    if checked.violation is not None:
        _note_fused_fallback(state.get("trace_id"), checked.violation)
        return {}
    return {
        "summary": checked.text,
        "insights": [],
        "sources": _project_fused_sources(checked.text, by_key),
    }


def _fused_doc_parts(doc_hints: list[dict[str, str]]) -> list[str]:
    """注入段:标注=引用键(与净化合法集同源;缺失回退 source_ref 作块头说明)。"""
    return [source_line(h) for h in doc_hints[:DOC_HINT_LIMIT]]


def _fused_user(
    question: str,
    execution: ExecutionResult,
    stats: dict[str, object],
    parts: list[str],
    hint: str = "",
    *,
    registry_block: str = "",
    budget_tokens: int | None = None,
) -> tuple[str, dict[str, int], int]:
    """融合问答 user 文本(问题 + 内部意图提示 + 数据结果 + 文档内容 + 槽位契约块)。

    budget_tokens 给定时按预算收敛:问句、数据结果面与槽位契约块不可切(结果面
    不丢是融合道契约),文档块按命中次序从尾部裁剪(首位最高相关命中最后裁)。
    返回(文本, cut, 估算 token);未裁剪时文本与无预算路径逐字一致。
    """
    from kongming_agent.graph.summary_context import render_data_preview

    data_preview = render_data_preview(
        execution.columns, len(execution.rows), stats, execution.rows[:5]
    )
    head = f"问题:{question}"
    if hint:
        head += f"\n{hint}"
    tail = "\n\n回答:" + (f"\n\n{registry_block}" if registry_block else "")
    if not budget_tokens:
        text = f"{head}\n\n数据结果:\n{data_preview}\n\n文档内容:\n" + "\n\n".join(parts)
        return text + tail, {}, 0
    # 分段自带分隔符:整段丢弃后相邻块仍只留一个 \n\n,拼接结果不出现空档
    segments = [Segment("head", f"{head}\n\n数据结果:\n{data_preview}\n\n文档内容:\n")]
    total = len(parts)
    segments += [
        Segment(f"doc{i}", part if i == 0 else f"\n\n{part}", priority=total - i)
        for i, part in enumerate(parts)
    ]
    segments.append(Segment("tail", tail))
    result = converge(segments, budget_tokens)
    text = "".join(seg.text for seg in result.segments if seg.text)
    return text, result.cut, result.estimated_tokens


def _sanitize_fused(
    summary: str, doc_hints: list[dict[str, str]]
) -> tuple[str, dict[str, dict[str, str]]]:
    """确定性净化(零模型):合法键集=本节点下发父块集。

    与文档答案同一纪律:先按别名/后缀归一,再剥离负向断言分句内的引用
    (「文档未提及」不是证据),最后以过审正文投影 sources。
    """
    legal_keys = [str(h.get("citation_key") or "") for h in doc_hints]
    legal_keys = [k for k in legal_keys if k]
    sanitized = sanitize_citations(summary, legal_keys, build_citation_aliases(doc_hints))
    text, negative_stripped = strip_negative_citations(sanitized.text, sanitized.surviving_keys)
    by_key = {str(h.get("citation_key") or ""): h for h in doc_hints}
    if sanitized.stripped or negative_stripped:
        emit_event(
            "trace",
            {
                "node": "fused_answer",
                "fields": {
                    "kind": "citation_sanitize",
                    "stripped": sanitized.stripped,
                    "negative_stripped": negative_stripped,
                    "surviving": surviving_markers(text),
                },
            },
        )
    return text, by_key


def _project_fused_sources(
    final: str, by_key: dict[str, dict[str, str]]
) -> list[dict[str, object]]:
    """sources 投影以过审终稿为准(全剥回退纯数据答时自然为空)。"""
    sources: list[dict[str, object]] = []
    for key in surviving_markers(final):
        hit = by_key.get(key)
        if hit is None:
            continue
        sources.append(
            {
                "citation_key": key,
                "source_ref": str(hit.get("source_ref") or ""),
                "doc_name": str(hit.get("source_ref") or "").split(" §")[0],
            }
        )
    return sources

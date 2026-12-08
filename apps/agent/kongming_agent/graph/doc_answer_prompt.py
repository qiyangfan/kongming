"""文档/图片作答的提示装配与引用净化投影(doc_answer 节点调用)。"""

import logging
import re

from kongming_agent.graph.budget import PromptBudgetExceeded, Segment, converge, estimate_tokens
from kongming_agent.graph.citations import (
    build_citation_aliases,
    sanitize_citations,
    strip_all_citations,
    strip_negative_citations,
    surviving_markers,
)
from kongming_agent.graph.doc_prompt import (
    DOC_ANSWER_SYSTEM,
    IMAGE_ANSWER_SYSTEM,
    source_line,
)
from kongming_agent.graph.doc_subject import same_subject_docs
from kongming_agent.graph.question import answer_question_with_hint
from kongming_agent.graph.state import DOC_HINT_LIMIT, AgentState
from kongming_agent.graph.streams import emit_event

log = logging.getLogger(__name__)

_POLAR_END = re.compile(r"(?:吗|是否|能否|可否|能不能|可不可以)\s*[?？]?\s*$")
_NEGATIVE_START = re.compile(
    r"^\s*(?:不可以|不能|不是|否|文档中未提及|文档未提及|未提及|没有提及|未找到)"
)


def is_polar_negative_answer(question: str, summary: str) -> bool:
    """极性问题(是否/能否/…吗)以未覆盖/否定开头时,整答按无来源处理。"""
    return bool(_POLAR_END.search(question) and _NEGATIVE_START.search(summary))


def _candidate_line(hints: list[dict[str, str]]) -> str:
    """同主体候选文档指令行(无候选时为空串)。"""
    candidates = same_subject_docs(hints)
    if not candidates:
        return ""
    return "\n\n同主体候选文档(若正文/标题确认属于同一主体,必须逐条列出并标注来源): " + "、".join(
        candidates
    )


def _budgeted_doc_user(
    state: AgentState,
    parts: list[str],
    candidate_line: str,
    budget_tokens: int,
) -> tuple[str, dict[str, int], int, list[int]]:
    """按预算收敛的 user 文本;返回(文本, cut, 估算 token, 实际下发块下标)。

    问句不可切;文档块按命中次序从尾部裁剪(首位最高相关命中最后裁);候选行
    优先级最低——有块被裁时它必须先消失,否则会要求模型标注已裁掉的来源。
    分段自带分隔符:未裁剪时与无预算路径逐字一致;裁掉整段后相邻块之间仍只留
    一个 \\n\\n,拼接结果不出现空档。
    """
    question, hint = answer_question_with_hint(state)
    head = f"问题:{question}" + (f"\n{hint}" if hint else "")
    segments = [Segment("question", f"{head}\n\n文档内容:\n", priority=0)]
    total = len(parts)
    segments += [
        Segment(f"doc{i}", part if i == 0 else f"\n\n{part}", priority=total - i + 1)
        for i, part in enumerate(parts)
    ]
    if candidate_line:
        segments.append(Segment("candidates", candidate_line, priority=1))
    try:
        result = converge(segments, budget_tokens)
    except PromptBudgetExceeded:
        # 不可切段(问句)本身超预算:退化为只留首位命中,保证可答
        log.warning("文档答案提示超预算,仅保留首位命中")
        text = f"{head}\n\n文档内容:\n" + (parts[0] if parts else "")
        cut = {"doc_fallback_first_hit": 1}
        cut.update({f"doc{i}": 1 for i in range(1, len(parts))})
        return text, cut, estimate_tokens(text), ([0] if parts else [])
    kept = [int(seg.key[3:]) for seg in result.segments if seg.text and seg.key.startswith("doc")]
    texts = [seg.text for seg in result.segments if seg.text]
    return "".join(texts), dict(result.cut), result.estimated_tokens, kept


def build_doc_prompt(
    state: AgentState, doc_hints: list[dict[str, str]], budget_tokens: int | None = None
) -> tuple[str, str, list[dict[str, str]]]:
    """装配文档/图片问答的 system 与 user 文本,并回传实际下发的命中集。

    budget_tokens 给定时按预算收敛:问句不可切,文档块按命中次序从尾部裁剪
    (首位最高相关命中保留),避免 top-20 注入撑爆上下文;裁剪随 trace 下发。
    回传的命中集是净化与 sources 投影的唯一合法来源——被裁掉的块模型没见过,
    引用它就是幽灵来源。
    """
    if not doc_hints:
        # 纯图片直答必须用原始拼接问题(含附件描述段;入口 state 恒写入)
        return (
            IMAGE_ANSWER_SYSTEM,
            f"问题:{state['question']}\n\n回答:",  # pyright: ignore[reportTypedDictNotRequiredAccess]
            [],
        )
    hints = doc_hints[:DOC_HINT_LIMIT]
    parts = [source_line(h) for h in hints]
    candidate_line = _candidate_line(hints)
    if budget_tokens:
        user, cut, estimated, kept = _budgeted_doc_user(state, parts, candidate_line, budget_tokens)
        if cut:
            # 裁剪随 trace 下发(可观测,不静默降质)
            emit_event(
                "trace",
                {
                    "node": "doc_answer",
                    "fields": {
                        "kind": "prompt_budget",
                        "budget_tokens": budget_tokens,
                        "estimated_tokens": estimated,
                        "cut": cut,
                    },
                },
            )
        injected = [hints[i] for i in kept]
    else:
        question, hint = answer_question_with_hint(state)
        user = (
            f"问题:{question}"
            + (f"\n{hint}" if hint else "")
            + "\n\n文档内容:\n"
            + "\n\n".join(parts)
            + candidate_line
        )
        injected = hints
    return DOC_ANSWER_SYSTEM, user + "\n\n回答:", injected


def sanitize_doc_sources(
    summary: str, doc_hints: list[dict[str, str]], question: str = ""
) -> tuple[str, list[dict[str, str]], list[dict[str, str]]]:
    """返回净化后的正文、正文来源和仅被整答规则移除的相关参考。"""
    if not doc_hints:
        return summary, [], []
    legal_keys = [str(h.get("citation_key") or "") for h in doc_hints]
    legal_keys = [k for k in legal_keys if k]
    result = sanitize_citations(summary, legal_keys, build_citation_aliases(doc_hints))
    text, negative_stripped = strip_negative_citations(result.text, result.surviving_keys)
    keys = surviving_markers(text)
    sources: list[dict[str, str]] = []
    by_key = {str(h.get("citation_key") or ""): h for h in doc_hints}
    for key in keys:
        if not key:
            continue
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
    related_references: list[dict[str, str]] = []
    if sources and is_polar_negative_answer(question, text):
        text, polar_stripped = strip_all_citations(text, legal_keys)
        negative_stripped += polar_stripped
        related_references, sources = sources, []
    # 被剥离计数随 trace 下发(可观测;净化在输出护栏前完成)
    if result.stripped or negative_stripped:
        emit_event(
            "trace",
            {
                "node": "doc_answer",
                "fields": {
                    "kind": "citation_sanitize",
                    "stripped": result.stripped,
                    "negative_stripped": negative_stripped,
                    "surviving": keys,
                },
            },
        )
    return text, sources, related_references

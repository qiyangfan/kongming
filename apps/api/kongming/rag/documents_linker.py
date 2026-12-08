"""文档实体链接纯函数:子句候选选择、目标优先序与父块合并。

候选只来自调用方传入的当前租户/数据源画像与别名行;本模块不做 IO,
不读文档名/表名做特判。"""

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise

from kongming.rag.doc_links import normalize_link_key, normalize_match_text

PROFILE_MIN_SCORE = 0.55
MAX_LINKS = 2

_PRONOUN = re.compile(r"^(它|他|她|它们|他们|她们|这|那|该|此)")
_PAREN = re.compile(r"[（(]([^）)]+)[）)]")


@dataclass(frozen=True)
class ProfileAlias:
    """画像行中的标题/别名字段(精确匹配候选)。"""

    document_id: str
    title: str
    alias_keys: tuple[str, ...]


@dataclass(frozen=True)
class ProfileHit:
    """画像向量近邻命中(score=余弦相似度,越大越相似)。"""

    document_id: str
    title: str
    alias_keys: tuple[str, ...]
    score: float


@dataclass(frozen=True)
class ClauseLink:
    """一条子句的链接结论;applied=该目标是否真的补入了父块。"""

    index: int
    text: str
    document_id: str
    title: str
    target_key: str
    source: str
    score: float
    applied: bool = False
    secondary_document_id: str = ""
    secondary_title: str = ""
    secondary_target_key: str = ""
    secondary_score: float = 0.0
    secondary_source: str = ""

    def as_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "index": self.index,
            "text": self.text,
            "document_id": self.document_id,
            "title": self.title,
            "target_key": self.target_key,
            "source": self.source,
            "score": round(self.score, 6),
            "applied": self.applied,
        }
        if self.secondary_document_id:
            out["secondary_title"] = self.secondary_title
        return out


def title_aliases(value: str) -> tuple[str, ...]:
    """文档标题 → 精确别名键:全称、去括号主标题、括号内别名。

    只从标题结构派生,不按空格/标点切碎片;章节标题与链接标题由画像
    文本和链接图承担,避免「pod」「默认」一类泛词进入精确匹配。"""
    stem = re.sub(r"\.[^.]+$", "", str(value or "")).strip()
    keys: list[str] = []
    full = normalize_link_key(stem)
    if full:
        keys.append(full)
    main_key = normalize_link_key(_PAREN.sub("", stem).strip())
    if len(main_key) >= 2 and main_key not in keys:
        keys.append(main_key)
    for inner in _PAREN.findall(stem):
        key = normalize_link_key(inner)
        if len(key) >= 2 and key not in keys:
            keys.append(key)
    return tuple(keys)


@dataclass(frozen=True)
class ExactHit:
    """子句中的精确标题命中(位置=归一化子句下标,键长用于同位置排序)。"""

    document_id: str
    position: int
    key: str


def exact_document_hits(clause: str, aliases: Sequence[ProfileAlias]) -> list[ExactHit]:
    """子句里命中的精确标题文档,按出现位置/键长排序。

    同键多文档视为歧义:只有该文档的全部命中键都歧义时才整体排除;
    仍有唯一键命中的文档保留,避免先命中的泛键把后出现的精确标题挤掉。"""
    text = normalize_link_key(clause)
    key_docs: dict[str, set[str]] = {}
    per_doc: dict[str, list[tuple[int, int, str]]] = {}
    for row in aliases:
        for key in row.alias_keys:
            if len(key) < 2:
                continue
            pos = text.find(key)
            if pos < 0:
                continue
            key_docs.setdefault(key, set()).add(row.document_id)
            per_doc.setdefault(row.document_id, []).append((pos, -len(key), key))
    hits: list[ExactHit] = []
    for document_id, matches in per_doc.items():
        unique = [m for m in matches if len(key_docs[m[2]]) == 1]
        if not unique:
            continue
        best = min(unique, key=lambda m: (m[0], m[1]))
        hits.append(ExactHit(document_id=document_id, position=best[0], key=best[2]))
    hits.sort(key=lambda h: (h.position, -len(h.key), h.document_id))
    return hits


def _exact_allowed(hit: ExactHit) -> bool:
    """非句首的短标题不参与精确匹配(如「存储」);长名/专名可中句命中。"""
    return hit.position == 0 or len(hit.key) >= 4


_PHRASE_TOKEN = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]")


def _phrase_pairs(text: str) -> set[tuple[str, str]]:
    """文本 → 相邻词对(CJK 单字 + 英文/数字词);保留语序信号。"""
    units = _PHRASE_TOKEN.findall(unicodedata.normalize("NFKC", str(text)).lower())
    return set(pairwise(units))


def lexical_parent_scores(
    clause: str, parents: Sequence[tuple[str, str]]
) -> list[tuple[str, float]]:
    """父块内容与子句的相邻词对 IDF 重合度,按得分降序(纯函数)。

    IDF 按目标文档内父块集合计算,常见词对降权;返回空表示无词面证据。"""
    query = _phrase_pairs(clause)
    if not query or not parents:
        return []
    # 词对只切一次:df 与打分共用(每个父块正文切两遍是纯浪费)
    pairs_by_parent = [(parent_id, _phrase_pairs(content)) for parent_id, content in parents]
    df: dict[tuple[str, str], int] = {}
    for _, pairs in pairs_by_parent:
        for pair in pairs:
            df[pair] = df.get(pair, 0) + 1
    n = len(parents)
    weights = {pair: math.log((n + 1) / (df.get(pair, 0) + 1)) + 1 for pair in query}
    denom = sum(weights.values()) or 1.0
    out: list[tuple[str, float]] = []
    for parent_id, pairs in pairs_by_parent:
        score = sum(weight for pair, weight in weights.items() if pair in pairs) / denom
        if score > 0:
            out.append((parent_id, score))
    # 稳定排序:同分保留目标文档内 seq 顺序,避免随机 parent_id 决定并列候选。
    return sorted(out, key=lambda item: -item[1])


def mentions_target(content: str, *keys: str) -> bool:
    """父块正文是否提及目标文档键(归一后包含判断,不截断长正文)。"""
    text = normalize_match_text(content)
    return any(key and key in text for key in keys)


def _select_target(  # pylint: disable=too-many-return-statements
    *,
    clause: str,
    aliases: Sequence[ProfileAlias],
    profile_hits: Sequence[ProfileHit],
    covered: set[str],
    selected: set[str] | None = None,
) -> tuple[str, str, float] | None:
    """候选优先级:句首精确 > 强覆盖画像 > 未覆盖画像 > 未覆盖/已覆盖精确。"""
    exact_hits = exact_document_hits(clause, aliases)
    profiles = [hit for hit in profile_hits if hit.score >= PROFILE_MIN_SCORE]
    profile_uncovered = next((hit for hit in profiles if hit.document_id not in covered), None)
    exact_head = next((hit for hit in exact_hits if hit.position == 0), None)
    exact_uncovered = next(
        (hit for hit in exact_hits if hit.document_id not in covered and _exact_allowed(hit)),
        None,
    )
    exact_any = next((hit for hit in exact_hits if _exact_allowed(hit)), None)
    profile_any = profiles[0] if profiles else None
    if exact_head is not None:
        return exact_head.document_id, "exact", 1.0
    if (
        profile_any is not None
        and profile_any.document_id in covered
        and profile_any.document_id not in (selected or set())
        and (profile_uncovered is None or profile_any.score >= profile_uncovered.score + 0.05)
    ):
        return profile_any.document_id, "profile", profile_any.score
    if profile_uncovered is not None:
        return profile_uncovered.document_id, "profile", profile_uncovered.score
    if exact_uncovered is not None:
        return exact_uncovered.document_id, "exact", 1.0
    if exact_any is not None:
        return exact_any.document_id, "exact", 1.0
    if profile_any is not None:
        return profile_any.document_id, "profile", profile_any.score
    return None


def _choose(  # noqa: C901  # pylint: disable=too-many-locals  # 代词/上下文/二级目标/候选优先级单点
    *,
    index: int,
    clause: str,
    aliases: Sequence[ProfileAlias],
    profile_hits: Sequence[ProfileHit],
    covered: set[str],
    previous: ClauseLink | None,
    selected: set[str] | None = None,
) -> ClauseLink | None:
    """代词子句继承前句目标;其余按候选优先级选一个目标。

    句首标题即使文档已被原检索覆盖也优先:文档级覆盖不代表该子句需要的
    父块已在结果里(如长文档里承载下一跳实体的段落)。"""
    if _PRONOUN.match(clause.strip()) and previous is not None:
        if previous.secondary_document_id:
            return ClauseLink(
                index=index,
                text=clause,
                document_id=previous.secondary_document_id,
                title=previous.secondary_title,
                target_key=previous.secondary_target_key,
                source="pronoun",
                score=previous.secondary_score,
            )
        return ClauseLink(
            index=index,
            text=clause,
            document_id=previous.document_id,
            title=previous.title,
            target_key=previous.target_key,
            source="pronoun",
            score=previous.score,
        )
    context_doc = ""
    context_title = ""
    context_key = ""
    context_hit: ProfileHit | None = None
    if previous is not None:
        use_secondary = previous.secondary_source == "exact"
        context_doc = previous.secondary_document_id if use_secondary else previous.document_id
        context_title = previous.secondary_title if use_secondary else previous.title
        context_key = normalize_link_key(context_title)
        if len(context_key) >= 5:
            context_hit = next(
                (
                    hit
                    for hit in profile_hits
                    if hit.document_id == context_doc and hit.score >= 0.40
                ),
                None,
            )
    picked = _select_target(
        clause=clause,
        aliases=aliases,
        profile_hits=profile_hits,
        covered=covered,
        selected=selected,
    )
    forced_title = ""
    if picked is None:
        if context_hit is None:
            return None
        target, source, score = context_doc, "context", context_hit.score
        forced_title = context_title
    else:
        target, source, score = picked
        if (
            source == "profile"
            and context_hit is not None
            and target != context_doc
            and score <= context_hit.score + 0.12
        ):
            target, source, score = context_doc, "context", context_hit.score
            forced_title = context_title
    by_id = {row.document_id: row for row in aliases}
    profile_row = next((hit for hit in profile_hits if hit.document_id == target), None)
    alias_row = by_id.get(target)
    title = forced_title or (
        profile_row.title
        if profile_row is not None
        else alias_row.title
        if alias_row is not None
        else ""
    )
    if not title:
        return None
    target_key = normalize_link_key(title)
    exact_secondary = next(
        (
            hit
            for hit in exact_document_hits(clause, aliases)
            if hit.document_id != target and len(hit.key) >= 5
        ),
        None,
    )
    secondary = next(
        (
            hit
            for hit in profile_hits
            if hit.score >= PROFILE_MIN_SCORE
            and hit.document_id != target
            and hit.document_id not in covered
            and hit.title
        ),
        None,
    )
    secondary_doc = ""
    secondary_title = ""
    secondary_score = 0.0
    secondary_source = ""
    if exact_secondary is not None:
        alias_row = by_id.get(exact_secondary.document_id)
        secondary_title = alias_row.title if alias_row is not None else ""
        if secondary_title:
            secondary_doc = exact_secondary.document_id
            secondary_score = 1.0
            secondary_source = "exact"
    if not secondary_doc and secondary is not None:
        secondary_doc = secondary.document_id
        secondary_title = secondary.title
        secondary_score = secondary.score
        secondary_source = "profile"
    return ClauseLink(
        index=index,
        text=clause,
        document_id=target,
        title=title,
        target_key=target_key,
        source=source,
        score=score,
        secondary_document_id=secondary_doc,
        secondary_title=secondary_title,
        secondary_target_key=normalize_link_key(secondary_title) if secondary_title else "",
        secondary_score=secondary_score,
        secondary_source=secondary_source,
    )


def select_links(
    *,
    clauses: Sequence[str],
    aliases: Sequence[ProfileAlias],
    profile_hits: Mapping[int, Sequence[ProfileHit]],
    covered_documents: set[str],
) -> list[ClauseLink]:
    """逐子句选一个链接目标(代词继承前句;已选目标视为覆盖);输出按子句序。"""
    out: list[ClauseLink] = []
    previous: ClauseLink | None = None
    selected: set[str] = set()
    for index, clause in enumerate(clauses):
        link = _choose(
            index=index,
            clause=clause,
            aliases=aliases,
            profile_hits=profile_hits.get(index, ()),
            covered=covered_documents | selected,
            previous=previous,
            selected=selected,
        )
        if link is not None:
            out.append(link)
            selected.add(link.document_id)
            previous = link
    return out


def merge_link_parent_ids(
    parent_ids: Sequence[str],
    link_parents: Sequence[str],
    *,
    top_k: int,
) -> list[str]:
    """原序优先保留前 top_k-len(link) 个,链接父块补尾,再用原序补足。"""
    # 至少保留主路首位:链接块不能把主路 top-1 顶掉
    keep = max(top_k - len(link_parents), min(len(parent_ids), 1))
    merged: list[str] = []
    for pid in [*parent_ids[:keep], *link_parents, *parent_ids[keep:]]:
        if pid not in merged:
            merged.append(pid)
        if len(merged) >= top_k:
            break
    return merged[:top_k]

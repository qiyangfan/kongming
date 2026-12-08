"""文档复合问句多跳召回:分句、批量 embedding 与父块融合纯函数。"""

import logging
import re

from kongming.rag.models import rrf_fuse_ids
from kongming.rag.ports import EmbeddingPort

log = logging.getLogger(__name__)

MAX_DOC_SUBQUERIES = 3  # 多跳分句上限:原问 + 最多 3 条子问,防单请求召回放大
_MIN_CONTRAST_PART = 12  # 对比分句每段最短字符数:太短的分段不当作独立子问
_QUOTED_TEXT = re.compile(r"\"[^\"\n]{20,}\"|“[^”\n]{20,}”|「[^」\n]{20,}」|『[^』\n]{20,}』")
_CONTRAST_EN = re.compile(
    r"\s+(?:while|whereas|compared (?:to|with)|in contrast(?: to)?|unlike)\s+",
    re.I,
)
_CONTRAST_ZH = re.compile(r"[，,;；]\s*(?:而|但|然而|相比|对比|分别)\s*")


def _contrast_parts(question: str) -> list[str]:
    """按强对比/并列线索切分;命中引文结构时不切(引用内容不是子问)。

    只认能独立成问的强线索,且每段达到最短长度;切分失败返回空列表,
    由调用方保持单跳原路径。"""
    if _QUOTED_TEXT.search(question):
        return []
    parts = _CONTRAST_EN.split(question)
    if len(parts) < 2:
        parts = _CONTRAST_ZH.split(question)
    parts = [part.strip(" \t\r\n，,。;；?？") for part in parts if part.strip(" \t\r\n，,。;；?？")]
    if len(parts) < 2 or any(len(part) < _MIN_CONTRAST_PART for part in parts):
        return []
    return parts


def split_compound_queries(question: str) -> list[str]:
    """按问号/强对比线索切分多跳问句(通用结构信号,不看文档/租户)。

    问号优先;没有足够问号分段时退到 while/whereas/compared/然而/相比 等
    强线索,每段须达到最短长度且不切引文。无可用分段时返回空列表=按单跳
    原路径处理;分句超过上限时只取前 MAX_DOC_SUBQUERIES 条,原问始终作为
    独立召回锚点保留。
    """
    parts = [
        part.strip(" \t\r\n，,。;；")
        for part in re.split(r"[?？]", question)
        if part.strip(" \t\r\n，,。;；")
    ]
    if len(parts) < 2:
        parts = _contrast_parts(question)
    # 去重后再截断:重复子问会占掉名额,把后面真正不同的子问挤出去
    parts = list(dict.fromkeys(parts))
    if len(parts) < 2:
        return []
    return parts[:MAX_DOC_SUBQUERIES]


def merge_multihop_parent_ids(
    original: list[str],
    subquery_lists: list[list[str]],
    *,
    top_k: int,
    keep_original: int = 3,
) -> list[str]:
    """原始父块前 keep_original 名 + 子问父块 RRF 补足 top_k。

    原始问句是完整语义锚点,保留其最前名次防分句改写丢主题;子问只在
    剩余名额内补入,并对父块级 id 去重。无子问时原序返回。
    """
    if not subquery_lists:
        return original[:top_k]
    merged: list[str] = []
    for pid in original[:keep_original]:
        if pid not in merged:
            merged.append(pid)
    for pid in rrf_fuse_ids(subquery_lists, top=max(top_k * 4, 20)):
        if pid not in merged:
            merged.append(pid)
        if len(merged) >= top_k:
            break
    for pid in original[keep_original:]:
        if pid not in merged:
            merged.append(pid)
        if len(merged) >= top_k:
            break
    return merged[:top_k]


async def embed_queries(embedder: EmbeddingPort, queries: list[str]) -> list[list[float] | None]:
    """批量向量化多跳问句;整批失败按全部无向量降级,全文路仍可用。"""
    try:
        vectors = await embedder.embed(queries)
    except Exception:
        log.warning("文档多问句 embedding 失败(全部降级纯全文路)", exc_info=True)
        return [None] * len(queries)
    if len(vectors) != len(queries):
        log.warning("文档多问句 embedding 数量不符(降级纯全文路)")
        return [None] * len(queries)
    return list(vectors)

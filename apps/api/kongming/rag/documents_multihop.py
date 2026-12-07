"""文档复合问句多跳召回:分句、批量 embedding 与父块融合纯函数。"""

import logging
import re

from kongming.rag.models import rrf_fuse_ids
from kongming.rag.ports import EmbeddingPort

log = logging.getLogger(__name__)

MAX_DOC_SUBQUERIES = 3  # 多跳分句上限:原问 + 最多 3 条子问,防单请求召回放大


def split_compound_queries(question: str) -> list[str]:
    """按问号切分多跳问句(通用结构信号,不看文档/租户)。

    无问号或只剩单句时返回空列表=按单跳原路径处理;分句超过上限时
    只取前 MAX_DOC_SUBQUERIES 条,原问始终作为独立召回锚点保留。
    """
    parts = [
        part.strip(" \t\r\n，,。;；")
        for part in re.split(r"[?？]", question)
        if part.strip(" \t\r\n，,。;；")
    ]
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

"""document-rag 多跳子查询分解召回族:问句线索判定与子问补检。

原 documents_retrieval 内联块独立成模块,检索编排(retrieval)按原调用点
引用;依赖方向单向:本模块 ← documents_retrieval 的共享辅助,不反向引用。
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from kongming.rag.documents_multihop import embed_queries, split_compound_queries
from kongming.rag.documents_recall import (
    EntityGraphState,
    RecallPaths,
    expand_parent_ids_by_documents,
    fuse_paths,
    recall_vector_hits,
)
from kongming.rag.documents_refs import ENTITY_GRAPH_LIMITS, ENTITY_MIN_SHARED
from kongming.rag.entity_extract import EntityExtractorPort
from kongming.rag.ports import DocumentRepo, EmbeddingPort

if TYPE_CHECKING:
    from kongming.rag.documents_retrieval import RecallLimits

log = logging.getLogger(__name__)

# 组合词线索:直接判多跳
_MULTIHOP_CUE = re.compile(r"还有|还包括|还是|其他|另外|另一|对比|相比|两者|分别")
# 英文/跨语言线索:与中文线索同口径,只认比较/枚举/同一主体关系,不靠语料词表
_EN_MULTIHOP_CUE = re.compile(
    r"\b(?:which other|other companies|other filings|other 8-k|"
    r"compare|compared (?:to|with)|while|whereas|in contrast|unlike|"
    r"both|respectively|same (?:counterparty|entity|operator|company|provider|subject))\b",
    re.I,
)
# 枚举词:与「还/另」同现时才算线索(「还出现在哪些文档」是多跳)
_ENUM_CUE = re.compile(r"哪些|哪个|哪几|哪份|哪篇")
# 单字线索:单独出现会误判(「还款期限」「归还方式」「另一个人」)
_OTHER_CUE = re.compile(r"还|另")


def is_multihop_question(question: str) -> bool:
    """问句是否带多跳/并列线索(问句词面信号,不按语料特判)。

    「还/另」单字必须与枚举词同现才判多跳,否则会把「还款期限」「归还方式」
    「另一个人」这类单跳问句误判;英文线索按同一口径放行。
    """
    from kongming.rag.documents_retrieval import QUOTED_SPAN

    locator = QUOTED_SPAN.sub(" ", question)
    if _MULTIHOP_CUE.search(locator) is not None:
        return True
    if _EN_MULTIHOP_CUE.search(locator) is not None:
        return True
    return _OTHER_CUE.search(locator) is not None and _ENUM_CUE.search(locator) is not None


async def _gated_neighbor_hits(
    repo: DocumentRepo,
    extractor: EntityExtractorPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    vector_hits: list[dict[str, Any]],
    fulltext_hits: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], EntityGraphState, tuple[str, ...]]:
    """就绪门禁 + 触发条件 + 邻居路;返回 (邻居命中, 门禁状态, 桥接父块)。

    未就绪、未触发与判定异常都只给状态不查邻居,避免用部分索引做跨文档桥接。
    """
    try:
        # 索引构建期间(存在排队/执行中作业)不启用图路径
        anchor_ready = await repo.entity_index_ready(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
        )
    except Exception:
        log.warning("实体索引就绪查询失败(本次不启用图路径)", exc_info=True)
        return [], EntityGraphState(active=False, reason="error", coverage={}), ()
    if not anchor_ready:
        # 未就绪分两种:作业未清空(索引在变,结果不可比)与没有锚点角色实体(稳定态)
        try:
            pending = await repo.has_pending_entity_jobs(
                tenant_id=tenant_id, datasource_key=datasource_key
            )
        except Exception:
            log.warning("实体作业状态查询失败(按无锚点处理)", exc_info=True)
            pending = False
        reason = "jobs_pending" if pending else "no_anchor"
        return [], EntityGraphState(active=False, reason=reason, coverage={}), ()
    from kongming.rag.documents_retrieval import (
        bridge_needed,
        query_entity_names,
        recall_entity_graph,
    )

    # 多跳问句必然放行:先判定可省掉一次问句实体识别(LLM 出站)与一次 DB 覆盖判定
    if is_multihop_question(question):
        need_bridge = True
    else:
        names = await query_entity_names(
            repo,
            extractor,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            question=question,
        )
        need_bridge = len(names) >= ENTITY_MIN_SHARED and await bridge_needed(
            repo,
            names,
            [*vector_hits, *fulltext_hits],
            tenant_id=tenant_id,
            datasource_key=datasource_key,
        )
    if not need_bridge:
        return [], EntityGraphState(active=False, reason="not_triggered", coverage={}), ()
    return await recall_entity_graph(
        repo,
        vector_hits,
        fulltext_hits,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        limits=ENTITY_GRAPH_LIMITS,
        question=question,
    )


async def _recall_paths(
    repo: DocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    child_top_k: int,
    entity_extractor: EntityExtractorPort | None,
    vector: list[float] | None = None,
    embed: bool = True,
) -> RecallPaths:
    """两路召回 + 就绪门禁与触发条件后的实体图邻居路。

    向量失败降级纯全文;邻居路异常降级空路,不阻断既有两路。邻居路只在
    索引就绪(有锚点实体、无排队/执行中作业)且触发条件成立(首轮命中未
    覆盖问句实体,或问句带并列对比线索)时执行;未配置抽取、索引未就绪、
    未触发与异常都给出可观测原因,不把空路包装成已启用能力。
    vector 由调用方预置时直接复用(多问句批量 embedding);embed=False
    表示调用方已尝试过 embedding,失败时不再二次出站。
    """
    vector_hits, vector = await recall_vector_hits(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=question,
        child_top_k=child_top_k,
        vector=vector,
        embed=embed,
    )
    fulltext_hits = await repo.recall_children_fulltext(
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=question,
        top_k=child_top_k,
    )
    if entity_extractor is None:
        state = EntityGraphState(active=False, reason="entity_disabled", coverage={})
        return RecallPaths(vector_hits, fulltext_hits, [], state, query_vector=vector)
    neighbor_hits, state, bridge_parent_ids = await _gated_neighbor_hits(
        repo,
        entity_extractor,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=question,
        vector_hits=vector_hits,
        fulltext_hits=fulltext_hits,
    )
    return RecallPaths(
        vector_hits,
        fulltext_hits,
        neighbor_hits,
        state,
        query_vector=vector,
        bridge_parent_ids=bridge_parent_ids,
    )


async def _collect_subquery_parents(
    repo: DocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    subqueries: list[str],
    vectors: list[list[float] | None],
    limits: RecallLimits,
) -> tuple[list[list[str]], set[str]]:
    """子问走向量/全文并融合;返回父块序与命中文档集合。"""
    raw: list[list[str]] = []
    docs: set[str] = set()
    for idx, subquery in enumerate(subqueries, start=1):
        sub_parent_ids, doc = await _collect_one_subquery(
            repo,
            embedder,
            idx=idx,
            subquery=subquery,
            vectors=vectors,
            limits=limits,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
        )
        raw.append(sub_parent_ids)
        if doc:
            docs.add(doc)
    return raw, docs


async def _collect_one_subquery(
    repo: DocumentRepo,
    embedder: EmbeddingPort,
    *,
    idx: int,
    subquery: str,
    vectors: list[list[float] | None],
    limits: RecallLimits,
    tenant_id: str,
    datasource_key: str,
) -> tuple[list[str], str | None]:
    """单条子问的召回与融合;异常按空路降级(原问结果不得被阻断)。
    返回 (父块序, 首个命中文档名|None)。"""
    from kongming.rag.documents_refs import doc_name_from_ref

    try:
        sub_paths = await _recall_paths(
            repo,
            embedder,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            question=subquery,
            child_top_k=limits.child_top_k,
            entity_extractor=None,
            vector=vectors[idx],
            embed=False,
        )
    except Exception:  # 子问异常按空路降级,原问结果不得被阻断
        log.warning("文档子问召回失败(按空路处理, index=%d)", idx, exc_info=True)
        return [], None
    doc: str | None = None
    for hit in [*sub_paths.vector_hits, *sub_paths.fulltext_hits]:
        ref = str(hit.get("source_ref", ""))
        if ref:
            doc = doc_name_from_ref(ref)
            break
    _, _, sub_parent_ids = fuse_paths(
        sub_paths,
        fused_top=limits.parent_top_k * 2,
        parent_top_k=limits.parent_top_k * 2,
    )
    return sub_parent_ids, doc


async def _expand_subquery_parents(
    repo: DocumentRepo,
    *,
    tenant_id: str,
    datasource_key: str,
    raw: list[list[str]],
    vectors: list[list[float] | None],
    limits: RecallLimits,
) -> list[list[str]]:
    """对每个子问的父块序执行文档内父块证据扩展。"""
    out: list[list[str]] = []
    for idx, sub_parent_ids in enumerate(raw, start=1):
        out.append(
            await expand_parent_ids_by_documents(
                repo,
                tenant_id=tenant_id,
                datasource_key=datasource_key,
                parent_ids=sub_parent_ids,
                vector=vectors[idx],
                top_k=limits.parent_top_k,
            )
            if sub_parent_ids
            else []
        )
    return out


async def _recall_subquery_parents(
    repo: DocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    subqueries: list[str],
    vectors: list[list[float] | None],
    limits: RecallLimits,
    allow_same_doc_expansion: bool = False,
) -> tuple[list[list[str]], bool]:
    """子问只走向量/全文;返回父块序与是否跨文档分布。

    文档内父块扩展只在子问整体呈跨文档分布,或原问明确是多跳/并列形态时
    执行:单跳同文档子问原序返回,避免额外父块挤占证据;扩展失败仍按空
    扩展降级。"""
    raw, docs = await _collect_subquery_parents(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        subqueries=subqueries,
        vectors=vectors,
        limits=limits,
    )
    cross_doc = len(docs) >= 2
    if not cross_doc and not allow_same_doc_expansion:
        return raw, False
    out = await _expand_subquery_parents(
        repo,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        raw=raw,
        vectors=vectors,
        limits=limits,
    )
    return out, cross_doc


async def recall_with_decomposition(
    repo: DocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    limits: RecallLimits,
    entity_extractor: EntityExtractorPort | None,
) -> tuple[RecallPaths, list[str], list[list[str]], list[list[float] | None]]:
    """原问完整召回 + 子问补检;返回 (原问路径, 分句, 子问父块序, 子句向量)。"""
    subqueries = split_compound_queries(question)
    vectors: list[list[float] | None] = [None] * (1 + len(subqueries))
    if subqueries:
        vectors = await embed_queries(embedder, [question, *subqueries])
    paths = await _recall_paths(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=question,
        child_top_k=limits.child_top_k,
        entity_extractor=entity_extractor,
        vector=vectors[0] if subqueries else None,
        embed=not subqueries,
    )
    sub_parent_lists, cross_doc = await _recall_subquery_parents(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        subqueries=subqueries,
        vectors=vectors,
        limits=limits,
        allow_same_doc_expansion=is_multihop_question(question),
    )
    clause_vectors = vectors[1:] if subqueries else [paths.query_vector]
    return (
        replace(paths, cross_doc_hint=cross_doc),
        subqueries,
        sub_parent_lists,
        clause_vectors,
    )

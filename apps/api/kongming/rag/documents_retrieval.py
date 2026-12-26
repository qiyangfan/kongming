"""document-rag 检索面:small-to-big 召回编排(向量/全文/实体图/多跳/精排)。

摄取面(上传/画像/实体抽取)见 documents_ingest;本模块只做读取与编排,
产物 DocRetrieval(doc_hints + 子句实体链接计划)。
"""

import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from kongming.rag.doc_links import normalize_link_key, normalize_match_text
from kongming.rag.documents_ingest import (
    ENTITY_LEXICAL_LIMIT,
    EntityGraphLimits,
    coverage_with_ratios,
    derive_citation_key,
    doc_name_from_ref,
    graph_neighbor_hits,
)
from kongming.rag.documents_link_resolution import apply_entity_links as _apply_entity_links
from kongming.rag.documents_multihop import (
    merge_multihop_parent_ids,
)
from kongming.rag.documents_recall import (
    EntityGraphState,
    RecallPaths,
    expand_parent_ids_by_documents,
    finalize_evidence_parents,
    fuse_paths,
    merge_bridge_parent_ids,
    probe_paths,
)
from kongming.rag.documents_subquery import is_multihop_question, recall_with_decomposition
from kongming.rag.entity_extract import (
    EntityExtractError,
    EntityExtractorPort,
    canonical_entity_name,
    normalize_entity_name,
)
from kongming.rag.models import merge_with_quota
from kongming.rag.ports import (
    DocumentLinkRepo,
    DocumentRepo,
    DocumentStoreError,
    EmbeddingError,
    EmbeddingPort,
)
from kongming.rag.rerank import RerankError, RerankPort, record_rerank_usage

log = logging.getLogger(__name__)


# 召回级参数按代码版本固化(质量口径与索引文本/嵌入模型绑定):改值须过
# 检索评测矩阵并更新基线,不做运行时配置——线上行为必须与评测基线同源。
_CHILD_TOP_K = 8
_PARENT_TOP_K = 20  # 跨文档枚举题需要更多父块上下文;改值须过检索评测矩阵


@dataclass(frozen=True)
class RecallLimits:
    """召回级上限:主检索用缺省值,试跑可按请求覆盖父块上限。"""

    child_top_k: int = _CHILD_TOP_K
    parent_top_k: int = _PARENT_TOP_K


@dataclass(frozen=True)
class DocRetrieval:
    """文档检索产物:doc_hints + 子句实体链接计划。"""

    doc_hints: list[dict[str, str]]
    plan: dict[str, object] | None = None


_DEFAULT_LIMITS = RecallLimits()


def rank_parents_by_score(
    pool_ids: list[str],
    scores: list[float],
    id_to_parent: Mapping[str, str],
    *,
    threshold: float,
    top_k: int,
) -> list[str]:
    """精排分→父块序(纯函数;同父多子取最高分,阈值先滤候选,平分保 RRF
    首现序——sorted 稳定性)。低于阈值的候选被过滤;过滤后空=空列表(调用方
    按「文档未命中」收口)。"""
    parent_scores: dict[str, float] = {}
    for cid, sc in zip(pool_ids, scores, strict=True):
        if sc < threshold:
            continue
        pid = id_to_parent.get(cid)
        if pid is None:
            continue
        cur = parent_scores.get(pid)
        parent_scores[pid] = sc if cur is None else max(cur, sc)
    ranked = sorted(parent_scores.items(), key=lambda kv: kv[1], reverse=True)
    return [pid for pid, _ in ranked[:top_k]]


async def _rerank_parent_ids(
    repo: DocumentRepo,
    reranker: RerankPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    fused: list[str],
    id_to_parent: Mapping[str, str],
    fallback: list[str],
    top_k: int = _PARENT_TOP_K,
) -> list[str]:
    """精排级:融合后候选池扩量→子块正文打分→父块最高分截断 top_k。

    任何精排失败(超时/限流/不可用)降级 RRF-only 不阻断(单次
    调用粒度,不做熔断);成功/失败均留痕 sys_llm_usage(latency 只计出站
    打分本身,不含子块正文取回)。候选池无正文可打(全缺)按 RRF-only。"""
    pool = [str(cid) for cid in fused[: reranker.pool_topk]]
    texts_by_id = await repo.fetch_child_texts(
        tenant_id=tenant_id, datasource_key=datasource_key, child_ids=pool
    )
    pool = [cid for cid in pool if texts_by_id.get(cid, "").strip()]
    if not pool:
        return fallback
    started = time.monotonic()
    try:
        scores = await reranker.score(query=question, documents=[texts_by_id[c] for c in pool])
    except RerankError as e:
        log.warning("精排失败降级 RRF-only(reason=%s)", e.reason)
        await record_rerank_usage(
            model=reranker.model,
            tenant_id=tenant_id,
            latency_ms=int((time.monotonic() - started) * 1000),
            status="ERROR",
        )
        return fallback
    await record_rerank_usage(
        model=reranker.model,
        tenant_id=tenant_id,
        latency_ms=int((time.monotonic() - started) * 1000),
        status="SUCCESS",
    )
    return rank_parents_by_score(
        pool,
        scores,
        id_to_parent,
        threshold=reranker.score_threshold,
        top_k=top_k,
    )


async def query_entity_names(
    repo: DocumentRepo,
    extractor: EntityExtractorPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    lexical_limit: int = ENTITY_LEXICAL_LIMIT,
) -> set[str]:
    """问句实体识别(LLM)+词法兜底,统一为轻量规范形。"""
    names: set[str] = set()
    try:
        names.update(await extractor.query_entities(question))
    except EntityExtractError as e:
        log.warning("问句实体识别失败(降级词法兜底,reason=%s)", e.reason)
    except Exception:
        log.warning("问句实体识别失败(降级词法兜底)", exc_info=True)
    try:
        names.update(
            await repo.match_entity_names(
                tenant_id=tenant_id,
                datasource_key=datasource_key,
                question=question,
                limit=lexical_limit,
            )
        )
    except Exception:
        log.warning("实体词法兜底失败", exc_info=True)
    return {c for c in (canonical_entity_name(name) for name in names) if c}


def _contains_entity(blob: str, name: str) -> bool:
    """规范文本是否已包含某实体(ASCII 用词边界,中文用子串)。"""
    if not name:
        return True
    if name.isascii():
        return re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", blob) is not None
    return name in blob


async def bridge_needed(
    repo: DocumentRepo,
    names: set[str],
    hits: list[dict[str, Any]],
    *,
    tenant_id: str,
    datasource_key: str,
) -> bool:
    """首轮命中是否缺少问句实体:全被覆盖则不触发图路径(触发门控之一)。"""
    if not hits:
        return True
    try:
        texts = await repo.fetch_child_texts(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            child_ids=[str(hit["id"]) for hit in hits],
        )
    except Exception:
        log.warning("实体覆盖检查失败(按需要桥接处理)", exc_info=True)
        return True
    blob = normalize_entity_name("\n".join(texts.values()))
    return any(not _contains_entity(blob, name) for name in names)


def _promote_neighbor_parents(
    parent_ids: list[str],
    neighbor_hits: list[dict[str, Any]],
    *,
    top_k: int,
    keep_original: int = 6,
    per_doc: int = 2,
) -> list[str]:
    """多跳问句给跨文档邻居证据保留名额:原序前 keep + 每文档至多 per_doc 个。"""
    seen_docs: dict[str, int] = {}
    promoted: list[str] = []
    for hit in neighbor_hits:
        doc = doc_name_from_ref(str(hit.get("source_ref") or ""))
        if doc and seen_docs.get(doc, 0) >= per_doc:
            continue
        pid = str(hit.get("parent_id") or "")
        if not pid or pid in parent_ids or pid in promoted:
            continue
        if doc:
            seen_docs[doc] = seen_docs.get(doc, 0) + 1
        promoted.append(pid)
    if not promoted:
        return parent_ids
    # 提升总量封顶:邻居路最多拿走 top_k 的一半名额,其余留给主路
    promoted = promoted[: max(top_k // 2, 1)]
    # 原序保留量须给提升项让出位置:top_k ≤ keep_original 时原实现会把提升项
    # 整批截掉(等于没提升),故按 top_k - 提升数收窄(下限 0,允许提升项
    # 完全顶掉原序头部;尾部仍回填,主路 id 不会丢)
    return merge_with_quota(
        parent_ids,
        promoted,
        keep=max(min(keep_original, top_k - len(promoted)), 0),
        top_k=top_k,
    )


QUOTED_SPAN = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”|「[^」\n]*」|『[^』\n]*』")
_ALNUM_TOKEN = re.compile(r"[A-Za-z0-9]{3,}")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")


def _locator_overlap_score(question: str, content: str) -> int:
    """问句定位词在候选父块中的命中分(引文段不计分,纯函数)。

    中文二字组只在连续汉字段内成组(引文删除处/字母数字边界不成组),
    与字母数字同用归一后的正文匹配——否则正文里隔一个标点的词组会漏计,
    而问句里跨字母数字边界拼出的二字组会错计。"""
    locator = QUOTED_SPAN.sub(" ", question)
    norm_content = normalize_match_text(content)
    score = sum(
        len(token_key)
        for token in set(_ALNUM_TOKEN.findall(locator))
        if (token_key := normalize_link_key(token)) and token_key in norm_content
    )
    score += sum(
        1
        for seg in _CJK_RUN.findall(locator)
        for i in range(len(seg) - 1)
        if seg[i : i + 2] in norm_content
    )
    return score


@dataclass(frozen=True)
class _ParentHitStats:
    """首轮命中按父块聚合的计数/路数/最佳名次(种子选择输入)。"""

    order: list[str]
    counts: dict[str, int]
    routes: dict[str, set[str]]
    best_rank: dict[str, int]


def _parent_hit_stats(
    vector_hits: list[dict[str, Any]], fulltext_hits: list[dict[str, Any]]
) -> _ParentHitStats:
    """按父块聚合首轮命中:首现序、命中数、命中路数与两路最佳名次。"""
    order: list[str] = []
    counts: dict[str, int] = {}
    routes: dict[str, set[str]] = {}
    best_rank: dict[str, int] = {}
    for path, group in (("vector", vector_hits), ("fulltext", fulltext_hits)):
        for rank, hit in enumerate(group, start=1):
            pid = str(hit.get("parent_id") or "")
            if not pid:
                continue
            if pid not in counts:
                order.append(pid)
                routes[pid] = set()
            counts[pid] = counts.get(pid, 0) + 1
            routes[pid].add(path)
            best_rank[pid] = min(best_rank.get(pid, rank), rank)
    return _ParentHitStats(order=order, counts=counts, routes=routes, best_rank=best_rank)


async def _seed_child_ids(
    repo: DocumentRepo,
    *,
    tenant_id: str,
    datasource_key: str,
    vector_hits: list[dict[str, Any]],
    fulltext_hits: list[dict[str, Any]],
    limit: int,
    question: str,
    prefer_top_rank: bool = False,
) -> list[str]:
    """种子只取首轮最匹配的单个父块的子块,避免多文档噪声实体污染桥接目标。

    带引文的问题以两路最佳名次为主序(引文所在父块常常不是标题页);
    其他问题先按问句定位词重合度,再按命中次数与路数,避免干扰文档凭子块
    数量抢走种子。"""
    hits = [*vector_hits, *fulltext_hits]
    if not hits:
        return []
    stats = _parent_hit_stats(vector_hits, fulltext_hits)
    if not stats.order:
        return []
    if prefer_top_rank:
        parent_id = min(
            stats.order,
            key=lambda pid: (
                stats.best_rank[pid],
                -stats.counts[pid],
                -len(stats.routes[pid]),
                stats.order.index(pid),
            ),
        )
    else:
        try:
            rows = await repo.fetch_parents(tenant_id=tenant_id, parent_ids=stats.order)
        except Exception:
            log.warning("种子父块内容读取失败(按命中数选择)", exc_info=True)
            rows = []
        by_id = {str(row["id"]): row for row in rows if row.get("id")}
        parent_id = max(
            stats.order,
            key=lambda pid: (
                _locator_overlap_score(question, str(by_id.get(pid, {}).get("content") or "")),
                stats.counts[pid],
                len(stats.routes[pid]),
                -stats.order.index(pid),
            ),
        )
    ids = [str(hit["id"]) for hit in hits if str(hit.get("parent_id") or "") == parent_id]
    return list(dict.fromkeys(ids))[:limit]


async def recall_entity_graph(
    repo: DocumentRepo,
    vector_hits: list[dict[str, Any]],
    fulltext_hits: list[dict[str, Any]],
    *,
    tenant_id: str,
    datasource_key: str,
    limits: EntityGraphLimits,
    question: str,
) -> tuple[list[dict[str, Any]], EntityGraphState, tuple[str, ...]]:
    """实体图邻居路:覆盖门禁→种子→一跳;任一环节异常降级空路。"""
    try:
        coverage = await repo.entity_coverage(tenant_id=tenant_id, datasource_key=datasource_key)
    except Exception:
        log.warning("实体覆盖查询失败(降级空邻居路)", exc_info=True)
        return [], EntityGraphState(active=False, reason="error", coverage={}), ()
    seed_ids = await _seed_child_ids(
        repo,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        vector_hits=vector_hits,
        fulltext_hits=fulltext_hits,
        limit=limits.seed_limit,
        question=question,
        prefer_top_rank=bool(QUOTED_SPAN.search(question)),
    )
    try:
        siblings = await repo.seed_sibling_child_ids(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            seed_ids=seed_ids,
        )
    except Exception:
        log.warning("种子兄弟子块读取失败(仅用命中子块)", exc_info=True)
        siblings = []
    seed_ids = siblings or seed_ids
    return await graph_neighbor_hits(
        repo,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        seed_ids=seed_ids,
        coverage=coverage,
        limits=limits,
        question=question,
    )


async def _original_parent_ids(
    repo: DocumentRepo,
    reranker: RerankPort | None,
    paths: RecallPaths,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    limits: RecallLimits,
) -> tuple[list[str], list[str], dict[str, str]]:
    """原问父块序:先 RRF,精排启用且成功时替换;返回融合态供试跑。"""
    # 精排池不得小于两路融合池:父块窗口提到 20 后 pool_topk(20) 会把候选池反缩
    fused_top = (
        max(reranker.pool_topk, limits.parent_top_k * 2)
        if reranker is not None
        else limits.parent_top_k * 2
    )
    fused, id_to_parent, fallback = fuse_paths(
        paths,
        fused_top=fused_top,
        parent_top_k=limits.parent_top_k,
    )
    if reranker is not None and fused:
        return (
            await _rerank_parent_ids(
                repo,
                reranker,
                tenant_id=tenant_id,
                datasource_key=datasource_key,
                question=question,
                fused=fused,
                id_to_parent=id_to_parent,
                fallback=fallback,
                top_k=limits.parent_top_k,
            ),
            fused,
            id_to_parent,
        )
    return fallback, fused, id_to_parent


async def _recall_stage(
    repo: DocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    reranker: RerankPort | None = None,
    limits: RecallLimits = _DEFAULT_LIMITS,
    entity_extractor: EntityExtractorPort | None = None,
) -> dict[str, Any]:
    """共享召回段:两路召回(+门控后的邻居路)→RRF 融合→(可选精排)父块序。

    主检索(retrieve_docs)与试跑(probe_docs)同源:同配置同输入时父块序
    一致。两路命中行携带原生分(score:向量路=余弦距离、全文路=ts_rank,
    量纲互异,仅试跑逐路展示消费,主检索不读)。邻居路未生效时列表为空,
    RRF 融合结果与未引入该机制一致(逐字零回归)。

    多跳问句按问号切分后依次补检:原问保留前 3 个父块,子问只补剩余
    名额;无问号单跳问句不触发,路径与旧版逐字一致。子问只走向量/全文,
    不再重复问句实体识别与图邻居,避免按问句数放大 LLM/图查询成本。
    """
    # pylint: disable=too-many-locals  # 分句/链接/扩展/融合单点编排
    paths, subqueries, sub_parent_lists, clause_vectors = await recall_with_decomposition(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=question,
        limits=limits,
        entity_extractor=entity_extractor,
    )
    parent_ids, fused, id_to_parent = await _original_parent_ids(
        repo,
        reranker,
        paths,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=question,
        limits=limits,
    )
    parent_ids = merge_multihop_parent_ids(parent_ids, sub_parent_lists, top_k=limits.parent_top_k)
    if paths.neighbor_hits and is_multihop_question(question):
        parent_ids = _promote_neighbor_parents(
            parent_ids, paths.neighbor_hits, top_k=limits.parent_top_k
        )
    parent_ids = merge_bridge_parent_ids(
        parent_ids,
        paths.bridge_parent_ids,
        top_k=limits.parent_top_k,
        keep_original=(2 if len(paths.bridge_parent_ids) >= limits.parent_top_k // 2 else 6),
    )
    if is_multihop_question(question) and not subqueries:
        # 单句多跳没有子问可扩展:在已命中文档内补一条父块邻域证据
        parent_ids = await expand_parent_ids_by_documents(
            repo,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            parent_ids=parent_ids,
            vector=paths.query_vector,
            top_k=limits.parent_top_k,
        )
    parent_ids = await finalize_evidence_parents(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        subqueries=subqueries,
        parent_ids=parent_ids,
        vector=paths.query_vector,
        cross_doc_hint=paths.cross_doc_hint,
        fused=fused,
        id_to_parent=id_to_parent,
        child_top_k=limits.child_top_k,
        parent_top_k=limits.parent_top_k,
    )
    clauses = subqueries or [question]
    # 链接用例只依赖画像别名/候选窄面:SqlDocumentRepo 结构化满足 DocumentLinkRepo
    parent_ids, doc_plan = await _apply_entity_links(
        cast("DocumentLinkRepo", repo),
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        clauses=clauses,
        clause_vectors=clause_vectors,
        parent_ids=parent_ids,
        top_k=limits.parent_top_k,
    )
    return {
        "vector_hits": paths.vector_hits,
        "fulltext_hits": paths.fulltext_hits,
        "neighbor_hits": paths.neighbor_hits,
        "entity_graph": paths.graph_state.as_dict() if paths.graph_state is not None else None,
        "fused": fused,
        "id_to_parent": id_to_parent,
        "parent_ids": parent_ids,
        "query_decomposition": subqueries,
        "doc_plan": doc_plan,
    }


async def _stage_with_parents(
    repo: DocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    reranker: RerankPort | None,
    entity_extractor: EntityExtractorPort | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """执行共享召回段并按父块序取回父块行;返回 (召回段结果, 父块行)。"""
    stage = await _recall_stage(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=question,
        reranker=reranker,
        entity_extractor=entity_extractor,
    )
    parents = await repo.fetch_parents(tenant_id=tenant_id, parent_ids=stage["parent_ids"])
    return stage, parents


def _retrieved_docs(parent_ids: list[str], parents: list[dict[str, Any]]) -> list[dict[str, str]]:
    """父块行按父块序投影为检索产物(引用键由父块主键派生);缺行的父块跳过。"""
    by_id = {str(p["id"]): p for p in parents}
    out: list[dict[str, str]] = []
    for pid in parent_ids:
        if pid not in by_id:
            continue
        p = by_id[pid]
        ref = str(p["source_ref"])
        # citation_key 由父块主键派生(改名/重切块不改变键)
        key = derive_citation_key(parent_id=pid, doc_name=doc_name_from_ref(ref))
        out.append(
            {
                "citation_key": key,
                "source_ref": ref,
                "content": str(p["content"]),
            }
        )
    return out


async def retrieve_docs_with_plan(
    repo: DocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    reranker: RerankPort | None = None,
    entity_extractor: EntityExtractorPort | None = None,
) -> DocRetrieval:
    """检索并返回 doc_hints + 子句实体链接计划;已知降级域失败降级空。

    降级域=嵌入/精排/实体抽取/SQL 故障(检索管线自身的可预期失败);
    编程错误(TypeError/AttributeError 等)不吞,向上抛由 router 统一 500,
    不把缺陷静默变成「无文档结果」。"""
    try:
        stage, parents = await _stage_with_parents(
            repo,
            embedder,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            question=question,
            reranker=reranker,
            entity_extractor=entity_extractor,
        )
        return DocRetrieval(
            doc_hints=_retrieved_docs(stage["parent_ids"], parents),
            plan=stage.get("doc_plan"),
        )
    except (EmbeddingError, RerankError, EntityExtractError, DocumentStoreError):
        log.warning("文档检索失败(降级空)", exc_info=True)
        return DocRetrieval([])


async def retrieve_docs(
    repo: DocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    reranker: RerankPort | None = None,
    entity_extractor: EntityExtractorPort | None = None,
) -> list[dict[str, str]]:
    """兼容入口:只返回文档段(既有调用方零改动)。"""
    return (
        await retrieve_docs_with_plan(
            repo,
            embedder,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            question=question,
            reranker=reranker,
            entity_extractor=entity_extractor,
        )
    ).doc_hints


def _probe_parent_rows(
    parent_ids: list[str], parents: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """试跑父块回填(名次=父块序位);缺行的父块跳过。"""
    by_id = {str(p["id"]): p for p in parents}
    parent_rows: list[dict[str, Any]] = []
    for rank, pid in enumerate(parent_ids, start=1):
        p = by_id.get(pid)
        if p is None:
            continue
        ref = str(p["source_ref"])
        doc_name = doc_name_from_ref(ref)
        parent_rows.append(
            {
                "parent_id": pid,
                "seq": int(p["seq"]),
                "doc_name": doc_name,
                "source_ref": ref,
                "citation_key": derive_citation_key(parent_id=pid, doc_name=doc_name),
                "content": str(p["content"]),
                "rank": rank,
            }
        )
    return parent_rows


async def probe_docs(
    repo: DocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    reranker: RerankPort | None = None,
    parent_top_k: int = _PARENT_TOP_K,
    entity_extractor: EntityExtractorPort | None = None,
) -> dict[str, Any]:
    """检索试跑(只读零副作用):逐路命中+融合名次+父块回填,与主检索同源。

    与 retrieve_docs 共享 _recall_stage(同配置同输入父块序一致);异常不吞
    (区别于主检索的降级空收口,试跑失败应显式暴露);不落业务数据不失效
    缓存(出站级用量留痕 sys_llm_usage 与主检索同口径)。邻居路仅在实体图
    门禁通过时出现在逐路面,门禁原因与覆盖计数随 entity_graph 一并返回。"""
    stage = await _recall_stage(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=question,
        reranker=reranker,
        limits=RecallLimits(parent_top_k=parent_top_k),
        entity_extractor=entity_extractor,
    )
    parent_ids = stage["parent_ids"][:parent_top_k]
    parents = await repo.fetch_parents(tenant_id=tenant_id, parent_ids=parent_ids)
    graph = dict(stage["entity_graph"])
    if not graph.get("coverage"):
        # 门禁不通过时主检索路径不查覆盖(省一次聚合);试跑是诊断入口,补齐覆盖计数
        try:
            graph["coverage"] = coverage_with_ratios(
                await repo.entity_coverage(tenant_id=tenant_id, datasource_key=datasource_key)
            )
        except Exception:
            log.warning("试跑补查实体覆盖失败", exc_info=True)
    return {
        "paths": probe_paths(stage),
        "fused_children": [
            {
                "child_id": str(cid),
                "parent_id": stage["id_to_parent"].get(str(cid)),
                "rank": rank,
            }
            for rank, cid in enumerate(stage["fused"], start=1)
        ],
        "parents": _probe_parent_rows(parent_ids, parents),
        # 门禁状态随既有试跑端点返回(未生效时给出原因),不新增公开端点
        "entity_graph": graph,
        "query_decomposition": list(stage.get("query_decomposition") or []),
        "doc_plan": stage.get("doc_plan"),
    }

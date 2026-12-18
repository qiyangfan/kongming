"""文档实体链接用例:加载候选、解析证据并投影检索计划。"""

import logging
from dataclasses import dataclass
from typing import Any, Protocol, cast

from kongming.rag.doc_links import normalize_link_key
from kongming.rag.documents_linker import (
    MAX_LINKS,
    ClauseLink,
    ProfileAlias,
    ProfileHit,
    lexical_parent_scores,
    mentions_target,
    merge_link_parent_ids,
    select_links,
)
from kongming.rag.ports import EmbeddingPort

log = logging.getLogger(__name__)

_PROFILE_TOP_K = 3


class DocumentLinkRepository(Protocol):
    """实体链接用例所需的文档仓储操作。"""

    async def fetch_parents(self, *, tenant_id: str, parent_ids: list[str]) -> list[dict[str, Any]]:
        """读取当前命中的父块及其文档归属。"""
        ...

    async def profile_aliases(self, *, tenant_id: str, datasource_key: str) -> list[dict[str, Any]]:
        """读取当前数据源的文档画像别名。"""
        ...

    async def profile_candidates(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        vector: list[float],
        limit: int,
    ) -> list[dict[str, Any]]:
        """按向量读取画像候选。"""
        ...

    async def parents_for_documents(
        self, *, tenant_id: str, document_ids: list[str]
    ) -> list[dict[str, Any]]:
        """批量读取目标文档的父块。"""
        ...

    async def recall_parents_vector_in_documents(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        document_ids: list[str],
        vector: list[float],
        per_doc: int = 1,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """在指定文档集合中按向量补充父块。"""
        ...

    async def links_for_documents(
        self, *, tenant_id: str, datasource_key: str, document_ids: list[str]
    ) -> list[dict[str, Any]]:
        """读取指定文档的入库链接。"""
        ...


@dataclass(frozen=True)
class _LinkInputs:
    """实体链接阶段加载的画像候选及别名索引。"""

    covered_documents: set[str]
    aliases: list[ProfileAlias]
    alias_map: dict[str, str]
    alias_titles: dict[str, str]
    hits_by_clause: dict[int, list[ProfileHit]]


@dataclass(frozen=True)
class _LinkResolution:
    """证据解析产生的父块、应用状态及计划补充信息。"""

    parent_ids: list[str]
    applied_documents: set[str]
    rewritten_queries: list[str]
    overrides: dict[int, ClauseLink]


@dataclass(frozen=True)
class _PendingGraphFallback:
    """待在批量读取后评分的图候选及其顺序状态。"""

    link: ClauseLink
    graph_documents: list[str]
    applied_before: set[str]
    parent_ids_before: set[str]


@dataclass(frozen=True)
class _LinkEvidence:
    """单条链接解析出的父块与词向量查询信息。"""

    parent_id: str
    secondary_parent_ids: list[str]
    rewritten_query: str | None
    skip_graph_fallback: bool


@dataclass(frozen=True)
class _EntityLinkRequest:
    """一次实体链接解析所需的请求数据。"""

    tenant_id: str
    datasource_key: str
    clauses: list[str]
    clause_vectors: list[list[float] | None]
    parent_ids: list[str]
    top_k: int


@dataclass(frozen=True)
class _LinkEvidenceRequest:
    """目标证据阶段使用的已选链接与租户上下文。"""

    tenant_id: str
    datasource_key: str
    clause_vectors: list[list[float] | None]
    parent_ids: list[str]
    active_links: list[ClauseLink]
    all_links: list[ClauseLink]
    alias_map: dict[str, str]
    alias_titles: dict[str, str]


@dataclass(frozen=True)
class _LinkParentContext:
    """解析单条链接证据时共用的仓储与请求上下文。"""

    repo: DocumentLinkRepository
    embedder: EmbeddingPort
    tenant_id: str
    datasource_key: str
    clause_vectors: list[list[float] | None]
    pronoun_targets: set[str]
    parent_ids: list[str]
    link_parent_ids: list[str]
    active_link_count: int


@dataclass(frozen=True)
class _LinkEvidenceContext:
    """一轮父块证据解析中保持不变的数据。"""

    parent: _LinkParentContext
    active_links: list[ClauseLink]
    by_document: dict[str, list[tuple[str, str]]]
    alias_map: dict[str, str]


@dataclass
class _LinkResolutionState:
    """链接解析过程中逐步累积的父块与计划字段。"""

    parent_ids: list[str]
    applied_documents: set[str]
    rewritten_queries: list[str]
    overrides: dict[int, ClauseLink]
    pending_graph_fallbacks: list[_PendingGraphFallback]


def _alias_keys(value: object) -> tuple[str, ...]:
    """将画像行的 text[] 别名转换为字符串元组。"""
    if not isinstance(value, list):
        return ()
    return tuple(str(item) for item in cast("list[object]", value))


def _build_alias_index(
    alias_rows: list[dict[str, Any]],
) -> tuple[list[ProfileAlias], dict[str, str], dict[str, str]]:
    """将画像行整理为选择器候选、别名映射和标题映射。"""
    aliases = [
        ProfileAlias(
            document_id=str(row["document_id"]),
            title=str(row["title"]),
            alias_keys=_alias_keys(row.get("alias_keys")),
        )
        for row in alias_rows
    ]
    alias_map: dict[str, str] = {}
    alias_titles: dict[str, str] = {}
    for alias in aliases:
        alias_titles.setdefault(alias.document_id, alias.title)
        for key in (*alias.alias_keys, normalize_link_key(alias.title)):
            if key:
                alias_map.setdefault(key, alias.document_id)
    return aliases, alias_map, alias_titles


async def _load_profile_hits(
    repo: DocumentLinkRepository,
    *,
    tenant_id: str,
    datasource_key: str,
    clause_vectors: list[list[float] | None],
) -> dict[int, list[ProfileHit]]:
    """按子句向量读取画像候选，单个候选查询失败时跳过该子句。"""
    hits_by_clause: dict[int, list[ProfileHit]] = {}
    for index, vector in enumerate(clause_vectors):
        if vector is None:
            continue
        try:
            rows = await repo.profile_candidates(
                tenant_id=tenant_id,
                datasource_key=datasource_key,
                vector=vector,
                limit=_PROFILE_TOP_K,
            )
        except Exception:
            log.warning("文档画像候选查询失败(该子句跳过)", exc_info=True)
            continue
        hits_by_clause[index] = [
            ProfileHit(
                document_id=str(row["document_id"]),
                title=str(row["title"]),
                alias_keys=_alias_keys(row.get("alias_keys")),
                score=float(row["score"]),
            )
            for row in rows
        ]
    return hits_by_clause


def _graph_document_ids(
    graph_rows: list[dict[str, Any]],
    *,
    link_document_id: str,
    alias_map: dict[str, str],
) -> list[str]:
    """将链接行解析为有序去重的当前数据源文档 ID。"""
    document_ids: list[str] = []
    for graph_row in graph_rows:
        target_title = str(graph_row.get("target_title") or "")
        graph_document = alias_map.get(normalize_link_key(target_title))
        if not graph_document:
            graph_document = alias_map.get(str(graph_row.get("target_key") or ""))
        if (
            graph_document
            and graph_document != link_document_id
            and graph_document not in document_ids
        ):
            document_ids.append(graph_document)
    return document_ids


async def _read_parent_candidates(
    repo: DocumentLinkRepository,
    *,
    tenant_id: str,
    document_ids: list[str],
) -> dict[str, list[tuple[str, str]]]:
    """批量读取父块并按文档 ID 建立词面证据索引。"""
    rows = await repo.parents_for_documents(tenant_id=tenant_id, document_ids=document_ids)
    by_document: dict[str, list[tuple[str, str]]] = {}
    requested_documents = set(document_ids)
    for row in rows:
        document_id = str(row["document_id"])
        if document_id in requested_documents:
            by_document.setdefault(document_id, []).append((str(row["id"]), str(row["content"])))
    return by_document


async def _load_link_inputs(
    repo: DocumentLinkRepository,
    *,
    tenant_id: str,
    datasource_key: str,
    clause_vectors: list[list[float] | None],
    parent_ids: list[str],
) -> _LinkInputs:
    """加载当前父块归属、文档别名和每个子句的画像候选。"""
    parents = await repo.fetch_parents(tenant_id=tenant_id, parent_ids=parent_ids)
    covered_documents = {
        str(parent["document_id"]) for parent in parents if parent.get("document_id")
    }
    alias_rows = await repo.profile_aliases(tenant_id=tenant_id, datasource_key=datasource_key)
    aliases, alias_map, alias_titles = _build_alias_index(alias_rows)
    hits_by_clause = await _load_profile_hits(
        repo,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        clause_vectors=clause_vectors,
    )
    return _LinkInputs(
        covered_documents=covered_documents,
        aliases=aliases,
        alias_map=alias_map,
        alias_titles=alias_titles,
        hits_by_clause=hits_by_clause,
    )


async def _vector_anchor_parent(
    context: _LinkParentContext,
    link: ClauseLink,
) -> tuple[str, str, bool]:
    """通过锚定查询向量补取父块，并返回计划记录用的查询文本。"""
    vector = (
        context.clause_vectors[link.index] if link.index < len(context.clause_vectors) else None
    )
    query = f"{link.text} {link.title}".strip()
    try:
        vectors = await context.embedder.embed([query])
        vector = vectors[0] if vectors else vector
    except Exception:
        log.warning("实体锚定查询向量化失败(复用子句向量)", exc_info=True)
    if vector is None:
        return "", query, True
    try:
        rows = await context.repo.recall_parents_vector_in_documents(
            tenant_id=context.tenant_id,
            datasource_key=context.datasource_key,
            document_ids=[link.document_id],
            vector=vector,
            per_doc=1,
            limit=1,
        )
    except Exception:
        log.warning("实体锚定目标召回失败(跳过该链接)", exc_info=True)
        return "", query, True
    return (str(rows[0]["parent_id"]) if rows else ""), query, False


async def _resolve_link_parent(
    context: _LinkParentContext,
    link: ClauseLink,
    candidates: list[tuple[str, str]],
    phrase: list[tuple[str, float]],
) -> _LinkEvidence:
    """根据代词兄弟证据、词面分数或锚定向量选择目标父块。"""
    phrase_map = dict(phrase)
    if (
        link.secondary_document_id
        and link.secondary_source != "exact"
        and link.secondary_document_id in context.pronoun_targets
    ):
        keys = [link.secondary_target_key, normalize_link_key(link.secondary_title)]
        mentions = [
            (parent_id, content)
            for parent_id, content in candidates
            if mentions_target(content, *keys)
        ]
        if mentions:
            ranked = sorted(mentions, key=lambda item: -phrase_map.get(item[0], 0.0))
            secondary_parent_ids = [
                parent_id
                for parent_id, _content in ranked[:2]
                if parent_id not in context.parent_ids and parent_id not in context.link_parent_ids
            ]
            return _LinkEvidence("", secondary_parent_ids, None, True)

    if len(link.target_key) <= 4:
        parent_id = candidates[0][0] if context.active_link_count == 1 else ""
        return _LinkEvidence(parent_id, [], None, False)
    if phrase and phrase[0][1] >= 0.10:
        return _LinkEvidence(phrase[0][0], [], None, False)
    parent_id, query, skip_graph_fallback = await _vector_anchor_parent(context, link)
    return _LinkEvidence(parent_id, [], query, skip_graph_fallback)


def _should_follow_graph(
    *,
    link_position: int,
    link: ClauseLink,
    applied_documents: set[str],
    phrase: list[tuple[str, float]],
) -> bool:
    """判定弱画像目标是否需要沿前一跳链接图寻找证据。"""
    weak_target = (
        link_position > 0
        and link.document_id not in applied_documents
        and link.source in ("profile", "context")
        and link.score < 0.65
    )
    return weak_target and (not phrase or phrase[0][1] < 0.10)


async def _load_graph_targets(
    repo: DocumentLinkRepository,
    *,
    tenant_id: str,
    datasource_key: str,
    previous_document: str,
    link_document_id: str,
    alias_map: dict[str, str],
) -> list[str]:
    """读取前一目标链接并解析成当前数据源内的候选文档。"""
    graph_rows = await repo.links_for_documents(
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        document_ids=[previous_document],
    )
    return _graph_document_ids(
        graph_rows,
        link_document_id=link_document_id,
        alias_map=alias_map,
    )


async def _load_graph_parent_candidates(
    repo: DocumentLinkRepository,
    *,
    tenant_id: str,
    pending_graph_fallbacks: list[_PendingGraphFallback],
    by_document: dict[str, list[tuple[str, str]]],
) -> dict[str, list[tuple[str, str]]]:
    """为去重后的图目标一次性读取尚未缓存的父块。"""
    document_ids = list(
        dict.fromkeys(
            document_id
            for pending in pending_graph_fallbacks
            for document_id in pending.graph_documents
            if document_id not in by_document
        )
    )
    if not document_ids:
        return by_document
    graph_candidates = await _read_parent_candidates(
        repo,
        tenant_id=tenant_id,
        document_ids=document_ids,
    )
    return {
        **by_document,
        **{document_id: graph_candidates.get(document_id, []) for document_id in document_ids},
    }


def _best_graph_parent(
    pending: _PendingGraphFallback,
    by_document: dict[str, list[tuple[str, str]]],
) -> tuple[float, str, str] | None:
    """按词面得分和文档、父块标识选出图候选中的唯一父块。"""
    best: tuple[float, str, str] | None = None
    for graph_document in pending.graph_documents:
        graph_phrase = lexical_parent_scores(pending.link.text, by_document.get(graph_document, []))
        if not graph_phrase or graph_phrase[0][1] < 0.10:
            continue
        candidate = (graph_phrase[0][1], graph_document, graph_phrase[0][0])
        if best is None or candidate > best:
            best = candidate
    return best


def _apply_graph_fallbacks(
    pending_graph_fallbacks: list[_PendingGraphFallback],
    *,
    by_document: dict[str, list[tuple[str, str]]],
    alias_titles: dict[str, str],
    link_parent_ids: list[str],
    applied_documents: set[str],
    overrides: dict[int, ClauseLink],
) -> None:
    """按原链接顺序选择图证据并更新补充父块及计划覆盖。"""
    graph_applied_documents: set[str] = set()
    graph_parent_ids: set[str] = set()
    for pending in pending_graph_fallbacks:
        if pending.link.document_id in pending.applied_before | graph_applied_documents:
            continue
        best = _best_graph_parent(pending, by_document)
        if best is None:
            continue
        score, graph_document, graph_parent = best
        if graph_parent in pending.parent_ids_before | graph_parent_ids:
            continue
        link_parent_ids.append(graph_parent)
        applied_documents.add(graph_document)
        graph_applied_documents.add(graph_document)
        graph_parent_ids.add(graph_parent)
        graph_title = alias_titles.get(graph_document, "")
        if graph_title:
            overrides[pending.link.index] = ClauseLink(
                index=pending.link.index,
                text=pending.link.text,
                document_id=graph_document,
                title=graph_title,
                target_key=normalize_link_key(graph_title),
                source="graph",
                score=score,
            )


async def _process_active_link(
    link_position: int,
    context: _LinkEvidenceContext,
    state: _LinkResolutionState,
) -> None:
    """解析一条活动链接的直接证据并收集可能的图候选。"""
    link = context.active_links[link_position]
    candidates = context.by_document.get(link.document_id, [])
    if not candidates:
        return
    phrase = lexical_parent_scores(link.text, candidates)
    evidence = await _resolve_link_parent(context.parent, link, candidates, phrase)
    state.parent_ids.extend(evidence.secondary_parent_ids)
    if evidence.rewritten_query and evidence.rewritten_query not in state.rewritten_queries:
        state.rewritten_queries.append(evidence.rewritten_query)
    if evidence.skip_graph_fallback:
        return
    if (
        evidence.parent_id
        and evidence.parent_id not in context.parent.parent_ids
        and evidence.parent_id not in state.parent_ids
    ):
        state.parent_ids.append(evidence.parent_id)
        state.applied_documents.add(link.document_id)
    if not _should_follow_graph(
        link_position=link_position,
        link=link,
        applied_documents=state.applied_documents,
        phrase=phrase,
    ):
        return
    previous_document = str(context.active_links[link_position - 1].document_id)
    graph_documents = await _load_graph_targets(
        context.parent.repo,
        tenant_id=context.parent.tenant_id,
        datasource_key=context.parent.datasource_key,
        previous_document=previous_document,
        link_document_id=link.document_id,
        alias_map=context.alias_map,
    )
    if graph_documents:
        state.pending_graph_fallbacks.append(
            _PendingGraphFallback(
                link=link,
                graph_documents=graph_documents,
                applied_before=set(state.applied_documents),
                parent_ids_before=set(state.parent_ids),
            )
        )


async def _resolve_link_evidence(
    repo: DocumentLinkRepository,
    embedder: EmbeddingPort,
    request: _LinkEvidenceRequest,
) -> _LinkResolution:
    """按目标父块、锚点召回和链接图顺序解析补充证据。"""
    link_docs = list(dict.fromkeys(link.document_id for link in request.active_links))
    by_document = await _read_parent_candidates(
        repo,
        tenant_id=request.tenant_id,
        document_ids=link_docs,
    )
    state = _LinkResolutionState([], set(), [], {}, [])
    parent_context = _LinkParentContext(
        repo=repo,
        embedder=embedder,
        tenant_id=request.tenant_id,
        datasource_key=request.datasource_key,
        clause_vectors=request.clause_vectors,
        pronoun_targets={
            link.document_id for link in request.all_links if link.source == "pronoun"
        },
        parent_ids=request.parent_ids,
        link_parent_ids=state.parent_ids,
        active_link_count=len(request.active_links),
    )
    context = _LinkEvidenceContext(
        parent=parent_context,
        active_links=request.active_links,
        by_document=by_document,
        alias_map=request.alias_map,
    )
    for link_position in range(len(request.active_links)):
        await _process_active_link(link_position, context, state)

    by_document = await _load_graph_parent_candidates(
        repo,
        tenant_id=request.tenant_id,
        pending_graph_fallbacks=state.pending_graph_fallbacks,
        by_document=by_document,
    )
    _apply_graph_fallbacks(
        state.pending_graph_fallbacks,
        by_document=by_document,
        alias_titles=request.alias_titles,
        link_parent_ids=state.parent_ids,
        applied_documents=state.applied_documents,
        overrides=state.overrides,
    )
    return _LinkResolution(
        parent_ids=state.parent_ids,
        applied_documents=state.applied_documents,
        rewritten_queries=state.rewritten_queries,
        overrides=state.overrides,
    )


def _project_link_plan(
    clauses: list[str],
    links: list[ClauseLink],
    applied_documents: set[str],
    rewritten_queries: list[str],
    overrides: dict[int, ClauseLink],
) -> dict[str, object] | None:
    """将解析结果转换为检索计划；没有链接时不返回计划。"""
    by_index = {link.index: overrides.get(link.index, link) for link in links}
    plan_clauses = [
        (
            {
                **by_index[index].as_dict(),
                "applied": by_index[index].document_id in applied_documents,
            }
            if index in by_index
            else {
                "index": index,
                "text": clause,
                "document_id": "",
                "title": "",
                "target_key": "",
                "source": "none",
                "score": 0.0,
                "applied": False,
            }
        )
        for index, clause in enumerate(clauses)
    ]
    if not any(bool(item.get("document_id")) for item in plan_clauses):
        return None
    return {"clauses": plan_clauses, "rewritten_queries": rewritten_queries}


async def _resolve_entity_link_request(
    repo: DocumentLinkRepository,
    embedder: EmbeddingPort,
    request: _EntityLinkRequest,
) -> tuple[list[str], dict[str, object] | None]:
    """加载候选、解析链接并组合父块与计划结果。"""
    inputs = await _load_link_inputs(
        repo,
        tenant_id=request.tenant_id,
        datasource_key=request.datasource_key,
        clause_vectors=request.clause_vectors,
        parent_ids=request.parent_ids,
    )
    links = select_links(
        clauses=request.clauses,
        aliases=inputs.aliases,
        profile_hits=inputs.hits_by_clause,
        covered_documents=inputs.covered_documents,
    )
    ordered = [link for link in links if link.source != "context"]
    ordered += [link for link in links if link.source == "context"]
    active_links = ordered[:MAX_LINKS]
    resolution = await _resolve_link_evidence(
        repo,
        embedder,
        _LinkEvidenceRequest(
            tenant_id=request.tenant_id,
            datasource_key=request.datasource_key,
            clause_vectors=request.clause_vectors,
            parent_ids=request.parent_ids,
            active_links=active_links,
            all_links=links,
            alias_map=inputs.alias_map,
            alias_titles=inputs.alias_titles,
        ),
    )
    merged_parent_ids = merge_link_parent_ids(
        request.parent_ids, resolution.parent_ids, top_k=request.top_k
    )
    plan = _project_link_plan(
        request.clauses,
        links,
        resolution.applied_documents,
        resolution.rewritten_queries,
        resolution.overrides,
    )
    return merged_parent_ids, plan


async def apply_entity_links(
    repo: DocumentLinkRepository,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    clauses: list[str],
    clause_vectors: list[list[float] | None],
    parent_ids: list[str],
    top_k: int,
) -> tuple[list[str], dict[str, object] | None]:
    """解析子句实体链接并补充父块；失败时保留原父块序。"""
    request = _EntityLinkRequest(
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        clauses=clauses,
        clause_vectors=clause_vectors,
        parent_ids=list(parent_ids),
        top_k=top_k,
    )
    try:
        return await _resolve_entity_link_request(repo, embedder, request)
    except Exception:
        log.warning("文档实体链接失败(保持原序)", exc_info=True)
        return request.parent_ids[:top_k], None

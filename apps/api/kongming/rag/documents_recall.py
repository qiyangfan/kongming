"""文档召回叶子:多路命中结构、向量路与父块融合纯函数。"""

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from kongming.rag.doc_links import normalize_link_key, normalize_match_text
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.models import rrf_fuse_ids
from kongming.rag.ports import EmbeddingPort

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EntityGraphState:
    """单次检索的实体图门禁/观测状态(试跑观测消费)。"""

    active: bool
    reason: str
    coverage: dict[str, int | float]
    seed_children: int = 0
    seed_entities: int = 0
    candidates: int = 0
    truncated: bool = False
    seed_entity_names: tuple[str, ...] = ()
    bridge_docs: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """响应模型形态(键集固定,计数与比率并列;名字列表有界防响应膨胀)。"""
        return {
            "active": self.active,
            "reason": self.reason,
            "coverage": dict(self.coverage),
            "seed_children": self.seed_children,
            "seed_entities": self.seed_entities,
            "candidates": self.candidates,
            "truncated": self.truncated,
            "seed_entity_names": list(self.seed_entity_names),
            "bridge_docs": list(self.bridge_docs),
        }


@dataclass(frozen=True)
class RecallPaths:
    """一次召回的逐路命中与实体图状态(结构化返回,避免长解包)。"""

    vector_hits: list[dict[str, Any]]
    fulltext_hits: list[dict[str, Any]]
    neighbor_hits: list[dict[str, Any]]
    graph_state: EntityGraphState | None
    query_vector: list[float] | None = None
    cross_doc_hint: bool = False
    # 标题/锚点证据桥的父块:最终父块序为它们保留固定名额,不依赖 RRF 名次
    bridge_parent_ids: tuple[str, ...] = ()


def rrf_parent_ids(fused: list[str], id_to_parent: Mapping[str, str], *, top_k: int) -> list[str]:
    """RRF 名次→父块首现去重截断(未启用精排的既有路径;精排降级同源复用)。"""
    parent_ids: list[str] = []
    for cid in fused:
        pid = id_to_parent.get(str(cid))
        if pid and pid not in parent_ids:
            parent_ids.append(pid)
        if len(parent_ids) >= top_k:
            break
    return parent_ids


def fuse_paths(
    paths: RecallPaths, *, fused_top: int, parent_top_k: int
) -> tuple[list[str], dict[str, str], list[str]]:
    """逐路子块 id → RRF 融合序 → 父块首现序(纯函数,无 IO)。

    邻居路与向量/全文等权并入:是否参与由就绪门禁与触发条件决定,融合处不再
    二次降权(邻居路为空时结果与两路融合逐字一致)。
    """
    fused = rrf_fuse_ids(
        [
            [str(h["id"]) for h in paths.vector_hits],
            [str(h["id"]) for h in paths.fulltext_hits],
            [str(h["id"]) for h in paths.neighbor_hits],
        ],
        top=fused_top,
    )
    id_to_parent = {
        str(h["id"]): str(h["parent_id"])
        for h in [*paths.vector_hits, *paths.fulltext_hits, *paths.neighbor_hits]
    }
    return fused, id_to_parent, rrf_parent_ids(fused, id_to_parent, top_k=parent_top_k)


_PRONOUN = re.compile(r"^(它|他|她|它们|他们|她们|这|那|该|此)")


def pronoun_clause(subqueries: list[str]) -> str | None:
    """返回第一条以代词开头的后续子句;无则 None。"""
    for subquery in subqueries[1:]:
        if _PRONOUN.match(subquery):
            return subquery
    return None


def mentioned_unseen_titles(
    parents: list[dict[str, Any]], documents: list[dict[str, Any]]
) -> list[str]:
    """父块正文提及、但当前结果尚未覆盖的其他文档标题(去扩展名)。

    标题键走 normalize_link_key,正文走同规则但不截断的
    normalize_match_text(父块正文可超 512 字符),大小写/空格/标点
    差异不丢提及。"""
    current = {str(p["document_id"]) for p in parents if p.get("document_id")}
    body = normalize_match_text("\n".join(str(p.get("content") or "") for p in parents))
    out: list[str] = []
    seen: set[str] = set()
    for doc in documents:
        if str(doc["id"]) in current:
            continue
        stem = re.sub(r"\.[^.]+$", "", str(doc["doc_name"])).strip()
        key = normalize_link_key(stem)
        if len(key) >= 4 and key in body and key not in seen:
            seen.add(key)
            out.append(stem)
    return out


async def recall_simple_parent_ids(
    repo: SqlDocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    child_top_k: int,
    parent_top_k: int,
) -> list[str]:
    """桥接问句的轻量召回(向量+全文,不含实体/图路)。"""
    vector_hits, vector = await recall_vector_hits(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=question,
        child_top_k=child_top_k,
        vector=None,
        embed=True,
    )
    fulltext_hits = await repo.recall_children_fulltext(
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=question,
        top_k=child_top_k,
    )
    paths = RecallPaths(vector_hits, fulltext_hits, [], None, query_vector=vector)
    _, _, parent_ids = fuse_paths(
        paths,
        fused_top=parent_top_k * 2,
        parent_top_k=parent_top_k,
    )
    return parent_ids


async def _mention_lookup(
    repo: SqlDocumentRepo,
    *,
    tenant_id: str,
    datasource_key: str,
    parent_ids: list[str],
    fused: list[str],
    id_to_parent: Mapping[str, str],
) -> tuple[list[str], list[dict[str, Any]]]:
    """宽候选窗口 → (未覆盖文档标题, 父块行)。"""
    wide_ids = list(dict.fromkeys([*parent_ids, *rrf_parent_ids(fused, id_to_parent, top_k=20)]))
    parents = await repo.fetch_parents(tenant_id=tenant_id, parent_ids=wide_ids)
    documents = await repo.list_document_names(tenant_id=tenant_id, datasource_key=datasource_key)
    return mentioned_unseen_titles(parents, documents), parents


async def _bridge_extras_for_title(
    repo: SqlDocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    clause: str,
    title: str,
    parents: list[dict[str, Any]],
    parent_ids: list[str],
    child_top_k: int,
    parent_top_k: int,
) -> list[str]:
    """目标标题的提及父块 + 目标文档父块,最多各 1 个。

    正文提及匹配与标题键同源 normalize_link_key,大小写/标点差异不丢证据。"""
    title_key = normalize_link_key(title)
    body_hits = [
        str(p["id"])
        for p in parents
        if title_key
        and title_key in normalize_match_text(str(p.get("content") or ""))
        and str(p["id"]) not in parent_ids
    ][:1]
    bridge_ids = await recall_simple_parent_ids(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        question=f"{clause} {title}",
        child_top_k=child_top_k,
        parent_top_k=parent_top_k,
    )
    return [
        *body_hits,
        *[pid for pid in bridge_ids if pid not in parent_ids and pid not in body_hits],
    ][:2]


def _linked_target(
    by_key: dict[str, dict[str, Any]], link: Mapping[str, Any]
) -> dict[str, Any] | None:
    """链接行 → 未覆盖目标文档(先 target_key,再标题归一)。"""
    return by_key.get(str(link["target_key"])) or by_key.get(
        normalize_link_key(str(link["target_title"]))
    )


async def _link_bridge_extras(
    repo: SqlDocumentRepo,
    *,
    tenant_id: str,
    datasource_key: str,
    target_id: str,
    source_parent: str,
    parent_ids: list[str],
    vector: list[float],
) -> list[str]:
    """目标文档父块 + 链接来源父块,各最多 1 个。"""
    try:
        rows = await repo.recall_parents_vector_in_documents(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_ids=[target_id],
            vector=vector,
            per_doc=1,
            limit=1,
        )
    except Exception as exc:  # noqa: BLE001  # 文档链接差集查询降级
        log.warning("文档链接目标召回失败(跳过该链接): %s", exc)
        return []
    extras = [str(row["parent_id"]) for row in rows if str(row["parent_id"]) not in parent_ids][:1]
    if source_parent and source_parent not in parent_ids:
        extras.append(source_parent)
    return extras[:2]


async def bridge_document_links(
    repo: SqlDocumentRepo,
    *,
    tenant_id: str,
    datasource_key: str,
    parent_ids: list[str],
    vector: list[float] | None,
    top_k: int,
) -> list[str]:
    """按入库链接图补一跳:源文档链接到未覆盖目标文档时补源/目标父块。"""
    if vector is None or not parent_ids:
        return parent_ids[:top_k]
    try:
        parents = await repo.fetch_parents(tenant_id=tenant_id, parent_ids=parent_ids)
        current = {str(p["document_id"]) for p in parents if p.get("document_id")}
        links = await repo.links_for_documents(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_ids=list(current),
        )
        docs = await repo.list_document_names(tenant_id=tenant_id, datasource_key=datasource_key)
    except Exception as exc:  # noqa: BLE001  # 文档链接差集查询降级
        log.warning("文档链接图查询失败(保持原序): %s", exc)
        return parent_ids[:top_k]
    by_key = {
        normalize_link_key(str(d["doc_name"])): d for d in docs if str(d["id"]) not in current
    }
    for link in links:
        target = _linked_target(by_key, link)
        if target is None:
            continue
        extras = await _link_bridge_extras(
            repo,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            target_id=str(target["id"]),
            source_parent=str(link.get("source_parent_id") or ""),
            parent_ids=parent_ids,
            vector=vector,
        )
        if extras:
            return merge_expanded_parent_ids(parent_ids, extras, top_k=top_k)
    return parent_ids[:top_k]


async def bridge_pronoun_mentions(
    repo: SqlDocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    subqueries: list[str],
    parent_ids: list[str],
    fused: list[str],
    id_to_parent: Mapping[str, str],
    child_top_k: int,
    parent_top_k: int,
) -> list[str]:
    """第三跳:代词子句 + 未覆盖文档提及才桥接,最多补 2 个。

    先在宽候选窗口里找“提及目标文档”的父块,再召回目标文档内父块;
    两处证据一起替换尾部。无代词、无提及或失败均原序返回。
    """
    clause = pronoun_clause(subqueries)
    if clause is None or not parent_ids:
        return parent_ids[:parent_top_k]
    try:
        titles, parents = await _mention_lookup(
            repo,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            parent_ids=parent_ids,
            fused=fused,
            id_to_parent=id_to_parent,
        )
    except Exception:
        log.warning("文档提及桥接准备失败(保持原序)", exc_info=True)
        return parent_ids[:parent_top_k]
    for title in titles[:1]:
        try:
            extras = await _bridge_extras_for_title(
                repo,
                embedder,
                tenant_id=tenant_id,
                datasource_key=datasource_key,
                clause=clause,
                title=title,
                parents=parents,
                parent_ids=parent_ids,
                child_top_k=child_top_k,
                parent_top_k=parent_top_k,
            )
        except Exception:  # 第三跳失败按规格回退原序
            log.warning("文档提及桥接召回失败(保持原序)", exc_info=True)
            return parent_ids[:parent_top_k]
        if extras:
            return merge_expanded_parent_ids(parent_ids, extras, top_k=parent_top_k)
    return parent_ids[:parent_top_k]


async def finalize_evidence_parents(
    repo: SqlDocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    subqueries: list[str],
    parent_ids: list[str],
    vector: list[float] | None,
    cross_doc_hint: bool,
    fused: list[str],
    id_to_parent: Mapping[str, str],
    child_top_k: int,
    parent_top_k: int,
) -> list[str]:
    """复合问句最终证据编排:文档内扩展→父块向量→链接/代词桥接。"""
    if cross_doc_hint:
        parent_ids = await expand_parent_ids_by_documents(
            repo,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            parent_ids=parent_ids,
            vector=vector,
            top_k=parent_top_k,
        )
    if subqueries and pronoun_clause(subqueries):
        parent_ids = await bridge_document_links(
            repo,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            parent_ids=parent_ids,
            vector=vector,
            top_k=parent_top_k,
        )
    return await bridge_pronoun_mentions(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        subqueries=subqueries,
        parent_ids=parent_ids,
        fused=fused,
        id_to_parent=id_to_parent,
        child_top_k=child_top_k,
        parent_top_k=parent_top_k,
    )


def probe_paths(stage: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """试跑逐路命中(原生分);邻居路仅在实体图门禁通过时出现。"""

    def _hits(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "child_id": str(h["id"]),
                "parent_id": str(h["parent_id"]),
                "score": float(h["score"]),
            }
            for h in rows
        ]

    paths: dict[str, list[dict[str, Any]]] = {
        "vector": _hits(stage["vector_hits"]),
        "fulltext": _hits(stage["fulltext_hits"]),
    }
    graph = stage.get("entity_graph")
    if isinstance(graph, dict) and cast("dict[str, Any]", graph).get("active"):
        # 邻居路原生分=共享实体数;门禁未通过时该路不出现
        paths["neighbor"] = [
            {
                "child_id": str(h["id"]),
                "parent_id": str(h["parent_id"]),
                "score": float(h["match_count"]),
            }
            for h in stage["neighbor_hits"]
        ]
    return paths


async def recall_vector_hits(
    repo: SqlDocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    child_top_k: int,
    vector: list[float] | None,
    embed: bool,
) -> tuple[list[dict[str, Any]], list[float] | None]:
    """向量路:预置向量优先;返回 (命中, 实际使用的问句向量)。"""
    query_vector = vector
    if query_vector is None and embed:
        try:
            query_vector = (await embedder.embed([question]))[0]
        except Exception:
            log.warning("文档问句 embedding 失败(降级纯全文)", exc_info=True)
    if query_vector is None:
        return [], None
    try:
        hits = await repo.recall_children_vector(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            vector=query_vector,
            top_k=child_top_k,
        )
    except Exception:
        log.warning("文档向量路失败(降级纯全文)", exc_info=True)
        return [], query_vector
    else:
        return hits, query_vector


def merge_expanded_parent_ids(parent_ids: list[str], extras: list[str], *, top_k: int) -> list[str]:
    """扩展父块替换尾部原有父块;原序与父块去重保持。"""
    if not extras:
        return parent_ids[:top_k]
    # 至少保留主路首位:扩展块不能把主路 top-1 顶掉
    keep = parent_ids[: max(top_k - len(extras), min(len(parent_ids), 1))]
    merged: list[str] = []
    for pid in [*keep, *extras]:
        if pid not in merged:
            merged.append(pid)
    return merged[:top_k]


def merge_bridge_parent_ids(
    parent_ids: list[str],
    bridge_ids: tuple[str, ...],
    *,
    top_k: int,
    keep_original: int = 6,
) -> list[str]:
    """桥接证据父块占固定名额,不被向量/全文/普通邻居挤出窗口。

    主路保留前 keep_original 个父块(至少 1 个),其余名额按桥接顺序补入,
    再回填主路其余父块并去重;无桥接时原序截断。"""
    if not bridge_ids:
        return parent_ids[:top_k]
    keep = max(min(keep_original, top_k - 1), 1)
    bridge = list(dict.fromkeys(bridge_ids))[: max(top_k - keep, 0)]
    merged: list[str] = list(parent_ids[:keep])
    for pid in [*bridge, *parent_ids[keep:]]:
        if pid not in merged:
            merged.append(pid)
        if len(merged) >= top_k:
            break
    return merged[:top_k]


def _document_ids(parents: list[dict[str, Any]]) -> list[str]:
    """命中父块行 → 去重文档 id(结构派生,不读文档名)。"""
    return list({str(p["document_id"]) for p in parents if p.get("document_id")})


async def expand_parent_ids_by_documents(
    repo: SqlDocumentRepo,
    *,
    tenant_id: str,
    datasource_key: str,
    parent_ids: list[str],
    vector: list[float] | None,
    top_k: int,
    max_extra: int = 2,
) -> list[str]:
    """在已命中文档内补父块邻域:每文档一个额外父块,最多 max_extra 个。

    文档集合来自当前父块行(结构派生),不按文档名/租户判断;无向量或
    无文档命中时原序返回。补入位置在原问前三之后,尾部父块让位。
    """
    if vector is None or not parent_ids:
        return parent_ids[:top_k]
    try:
        parents = await repo.fetch_parents(tenant_id=tenant_id, parent_ids=parent_ids)
        doc_ids = _document_ids(parents)
        if not doc_ids:
            return parent_ids[:top_k]
        rows = await repo.recall_parents_vector_in_documents(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_ids=doc_ids,
            vector=vector,
            per_doc=3,
            limit=max_extra * 8,
        )
    except Exception:
        log.warning("父块文档扩展失败(保持原序)", exc_info=True)
        return parent_ids[:top_k]
    extras: list[str] = []
    seen_docs: set[str] = set()
    for row in rows:
        doc_id = str(row["document_id"])
        pid = str(row["parent_id"])
        if doc_id in seen_docs or pid in parent_ids:
            continue
        seen_docs.add(doc_id)
        extras.append(pid)
        if len(extras) >= max_extra:
            break
    return merge_expanded_parent_ids(parent_ids, extras, top_k=top_k)

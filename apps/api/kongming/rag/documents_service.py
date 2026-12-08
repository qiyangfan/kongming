"""document-rag 编排:上传分块落库 + small-to-big 检索。

与 RagService 并列的独立函数集(嵌入/召回复用既有端口形态);双通道隔离:
文档检索产物与 schema 通道(schema_hint/history_sql)互不混入。
"""

# pylint: disable=too-many-lines  # 上传/召回/多跳/画像编排单点;拆分随能力域重构

import asyncio
import hashlib
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, cast

from sqlalchemy.exc import IntegrityError

from kongming.config import get_settings
from kongming.rag.chunker import chunk_document, index_text
from kongming.rag.doc_links import normalize_link_key, normalize_match_text
from kongming.rag.documents_linker import (
    MAX_LINKS,
    ClauseLink,
    ProfileAlias,
    ProfileHit,
    lexical_parent_scores,
    mentions_target,
    merge_link_parent_ids,
    select_links,
    title_aliases,
)
from kongming.rag.documents_multihop import (
    embed_queries,
    merge_multihop_parent_ids,
    split_compound_queries,
)
from kongming.rag.documents_recall import (
    EntityGraphState,
    RecallPaths,
    expand_parent_ids_by_documents,
    finalize_evidence_parents,
    fuse_paths,
    merge_bridge_parent_ids,
    probe_paths,
    recall_vector_hits,
)
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.entity_extract import (
    EntityExtractError,
    EntityExtractorPort,
    canonical_entity_name,
    normalize_entity_name,
    normalize_entity_role,
)
from kongming.rag.entity_roles import ROLE_WEIGHTS, is_bridgeable_anchor
from kongming.rag.ports import EmbeddingPort, EntityGraphPort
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


@dataclass(frozen=True)
class EntityGraphLimits:
    """实体图邻居路的上限(随代码固化,不做运行时配置)。"""

    seed_limit: int = 5
    entity_seed_max: int = 8
    # 邻居候选上限:200 与 40 在 NTSB/K8s/默认/multihop 四套题集(1,410 题)上逐字
    # 相同,取 40 降低主路被挤占与邻居查询成本;若某语料出现召回回落,回退到 200
    neighbor_quota: int = 40
    min_coverage: float = 0.3


_DEFAULT_LIMITS = RecallLimits()
_ENTITY_GRAPH_LIMITS = EntityGraphLimits()
_EMBED_BATCH = 64  # agent /internal/embedding 单批上限(超限 422 静默死)
_PROFILE_CHARS = 800  # 画像只取文档名+首父块,控制一次额外 embedding 的输入体量
_PROFILE_TOP_K = 3  # 每子句画像候选数;目标选择只取最高分


def build_profile_payload(
    doc_name: str, chunks: list[dict[str, Any]]
) -> tuple[str, str, list[str]]:
    """分块产物 → (标题, 画像文本, 标题级别名键集);纯函数。

    别名只收文档名/标题(含括号内别名),不收章节标题或链接标题:
    这两类泛词会污染精确匹配;跨文档关系由画像文本向量与链接图承担。"""
    title = re.sub(r"\.[^.]+$", "", doc_name).strip() or doc_name
    parents = [str(c["content"]) for c in chunks if c["level"] == "PARENT"]
    first = parents[0] if parents else ""
    aliases: list[str] = []
    for value in (doc_name, title):
        for key in title_aliases(value):
            if key and key not in aliases:
                aliases.append(key)
    profile_text = (title + "\n" + first)[:_PROFILE_CHARS]
    return title, profile_text, aliases


async def build_document_profile(
    repo: SqlDocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    doc_id: str,
    doc_name: str,
    chunks: list[dict[str, Any]],
) -> None:
    """写文档画像;向量化/落库失败只留空画像,不阻断文档主流程。"""
    title, text, aliases = build_profile_payload(doc_name, chunks)
    vector: list[float] | None = None
    try:
        got = await embedder.embed([text])
        vector = got[0] if got else None
    except Exception:
        log.warning("文档画像向量化失败(降级空画像)", exc_info=True)
    try:
        await repo.upsert_profile(
            document_id=doc_id,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            title=title,
            profile_text=text,
            alias_keys=aliases,
            embedding=vector,
        )
        await repo.commit()
    except Exception:
        log.warning("文档画像落库失败(降级空画像)", exc_info=True)
        await repo.rollback()


async def build_document_profile_from_repo(
    repo: SqlDocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    doc_id: str,
    doc_name: str,
) -> None:
    """存量回填:从已落库父块重建画像(与上传同一纯函数);失败不阻断调用方。"""
    try:
        rows = await repo.list_chunks(doc_id=doc_id, tenant_id=tenant_id)
        chunks = [{"level": str(r["chunk_level"]), "content": str(r["content"])} for r in rows]
        await build_document_profile(
            repo,
            embedder,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            doc_id=doc_id,
            doc_name=doc_name,
            chunks=chunks,
        )
    except Exception:
        log.warning("存量文档画像构建失败(跳过该文档)", exc_info=True)
        await repo.rollback()


_ENTITY_LEXICAL_LIMIT = 20  # 词法兜底实体名上限(防高频词刷爆 join 键集)
_ENTITY_NAME_MAX = 200  # 伴表 name/name_normalized 列宽;超限名跳过防整批落库失败
_ENTITY_MIN_SHARED = 1  # 单个稀有锚点实体(运营商/注册号)即可构成跨文档桥接
_PROBE_NAME_LIMIT = 20  # 试跑观测里的锚点名/桥接文档条数上限(有界,防响应膨胀)
# 同一子块内归并键重复时保留角色更明确的一行(权重与邻居路 SQL 同源)
_ROLE_PRIORITY = ROLE_WEIGHTS


def _coverage_with_ratios(counts: Mapping[str, int]) -> dict[str, int | float]:
    """覆盖计数附加三层比率(子块口径是门禁口径;分母 0 记 0.0)。"""
    out: dict[str, int | float] = dict(counts)
    for layer in ("documents", "parents", "children"):
        total = int(counts.get(f"{layer}_total", 0))
        covered = int(counts.get(f"{layer}_with_entities", 0))
        out[f"{layer}_coverage"] = (covered / total) if total else 0.0
    return out


def build_entity_graph_state(
    *,
    coverage: Mapping[str, int],
    min_coverage: float,
) -> EntityGraphState:
    """实体图覆盖门禁判定:索引非空 + 子块覆盖达标两关。

    未配置抽取、索引未就绪与未触发由调用方直接给出状态;这里只判覆盖,
    原因进入试跑观测,避免把空索引包装成已启用能力。
    """
    merged = _coverage_with_ratios(coverage)
    if int(coverage.get("entity_rows", 0)) == 0:
        reason = "empty_index"
    elif float(merged.get("children_coverage", 0.0)) < min_coverage:
        reason = "coverage_low"
    else:
        reason = "ok"
    return EntityGraphState(
        active=reason == "ok",
        reason=reason,
        coverage=merged,
    )


def _alias_keys(value: object) -> tuple[str, ...]:
    """画像行的 text[] 别名 → 字符串元组;缺失/畸形按空集。"""
    if not isinstance(value, list):
        return ()
    return tuple(str(item) for item in cast("list[object]", value))


def _title_subject_seed(content: str | None) -> str:
    """父块标题行的主体名(标题形如「# 编号 — 主体」;无分隔返回空)。

    标题主体常是运营商/机构;作为额外种子可补齐高频部件词挤掉的桥接锚点。
    只处理确定性分隔符,不猜测自由文本。"""
    if not content:
        return ""
    first = content.splitlines()[0].lstrip("# \t").strip()
    for sep in ("—", "–", " - "):
        # 只认恰有一个分隔符的标题行:多分隔符时取末段会落到日期/尾注上
        if first.count(sep) != 1:
            continue
        tail = first.split(sep, 1)[1].strip(" \t.,;:，。；：、")
        if 1 < len(tail) <= _ENTITY_NAME_MAX:
            canonical = canonical_entity_name(tail)
            # 与实体种子同一具体性约束:日期/泛机构词不当桥接键
            return canonical if is_bridgeable_anchor(canonical) else ""
    return ""


def _title_subject_variants(title_subject: str, names: list[str]) -> list[str]:
    """标题主体的可用匹配键:主体本身 + 种子锚点中更短的词头变体。

    只从种子文档已有锚点里取变体,不猜自由文本;用于标题「…Center」而正文
    证据只写「…」的形态,避免组织类型尾词导致精确键漏接。"""
    out = [title_subject] if title_subject else []
    out.extend(
        name
        for name in sorted((n for n in names if n and n != title_subject), key=len, reverse=True)
        if title_subject.startswith(name + " ")
    )
    return out


def _order_bridge_rows(
    title_rows: list[dict[str, Any]], evidence_rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """桥接行顺序:每份文档先标题+首条正文证据,再放第二条正文证据。

    这样在桥接名额有限时,所有文档都能拿到标题与首条证据,不会因前几份
    文档的第二条证据占满名额而漏掉后面的文档。"""
    first_evidence: dict[str, dict[str, Any]] = {}
    first_seq: dict[str, int] = {}
    extra_evidence: list[dict[str, Any]] = []
    for row in evidence_rows:
        doc = str(row.get("source_ref") or "").split(" §")[0]
        seq = int(row.get("parent_seq") or 0)
        if doc not in first_evidence:
            first_evidence[doc] = row
            first_seq[doc] = seq
        elif seq and seq < first_seq[doc]:
            extra_evidence.append(first_evidence[doc])
            first_evidence[doc] = row
            first_seq[doc] = seq
        else:
            extra_evidence.append(row)
    out: list[dict[str, Any]] = []
    for title in title_rows:
        out.append(title)
        doc = str(title.get("source_ref") or "").split(" §")[0]
        evidence = first_evidence.pop(doc, None)
        if evidence is not None:
            out.append(evidence)
    out.extend(first_evidence.values())
    out.extend(extra_evidence)
    return out


async def _bridge_title_rows(
    repo: EntityGraphPort,
    *,
    tenant_id: str,
    datasource_key: str,
    seed_ids: list[str],
    names: list[str],
    title_subject: str,
    limit: int,
) -> list[dict[str, Any]]:
    """标题主体桥的候选行:标题父块 + 正文证据父块,按可用变体回退。

    同一主体在标题与正文可能是不同写法(如 Center/Inc 尾词),只用种子
    文档已出现的锚点变体,不猜自由文本;两处查询异常均降级为空。"""
    if not title_subject:
        return []
    for variant in _title_subject_variants(title_subject, names):
        try:
            title_rows = await repo.title_bridge_children(
                tenant_id=tenant_id,
                datasource_key=datasource_key,
                seed_ids=seed_ids,
                name=variant,
                limit=limit,
            )
        except Exception:
            log.warning("标题主体桥接失败(保留普通邻居路)", exc_info=True)
            title_rows = []
        if not title_rows:
            continue
        try:
            evidence_rows = await repo.anchor_evidence_children(
                tenant_id=tenant_id,
                datasource_key=datasource_key,
                seed_ids=seed_ids,
                name=variant,
                limit=limit,
            )
        except Exception:
            log.warning("锚点正文证据桥接失败(保留普通邻居路)", exc_info=True)
            evidence_rows = []
        return _order_bridge_rows(title_rows, evidence_rows)
    return []


def _merge_bridge_rows(
    rows: list[dict[str, Any]], bridge: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """桥接行前置,普通邻居行按子块 id 去重。"""
    if not bridge:
        return rows
    seen = {str(row.get("id") or "") for row in bridge}
    return [*bridge, *(row for row in rows if str(row.get("id") or "") not in seen)]


def _record_graph_state(
    state: EntityGraphState,
    *,
    seed_ids: list[str],
    names: list[str],
    rows: list[dict[str, Any]],
    limits: EntityGraphLimits,
) -> EntityGraphState:
    """把种子计数/候选数与桥接文档写入门禁状态(有界可解释)。"""
    bridge_docs = tuple(
        dict.fromkeys(
            str(row.get("source_ref") or "").split(" §")[0] for row in rows if row.get("source_ref")
        )
    )[:_PROBE_NAME_LIMIT]
    return replace(
        state,
        seed_children=len(seed_ids),
        seed_entities=len(names),
        seed_entity_names=tuple(names[:_PROBE_NAME_LIMIT]),
        candidates=len(rows),
        truncated=len(rows) > limits.neighbor_quota,
        bridge_docs=bridge_docs,
    )


async def _graph_neighbor_hits(
    repo: EntityGraphPort,
    *,
    tenant_id: str,
    datasource_key: str,
    seed_ids: list[str],
    coverage: Mapping[str, int],
    limits: EntityGraphLimits,
    question: str,
) -> tuple[list[dict[str, Any]], EntityGraphState, tuple[str, ...]]:
    """种子实体→一跳邻居子块;覆盖/索引/异常任一不满足时降级空路。

    只取种子块自身实体(不递归);邻居要求共享 ≥_ENTITY_MIN_SHARED 个实体
    且排除种子块自身;配额按部署上限截断并记录是否发生截断。返回的第三个
    值是标题/锚点证据父块,供最终父块序保留固定名额。
    """
    state = build_entity_graph_state(coverage=coverage, min_coverage=limits.min_coverage)
    if not state.active or not seed_ids:
        return [], state, ()
    bridge: list[dict[str, Any]] = []
    try:
        title_subject = ""
        try:
            title_subject = _title_subject_seed(
                await repo.seed_parent_content(
                    tenant_id=tenant_id,
                    datasource_key=datasource_key,
                    seed_ids=seed_ids,
                )
            )
        except Exception:
            log.warning("种子父块标题读取失败(不补标题主体)", exc_info=True)
        names, rows = await repo.neighbor_children(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            seed_ids=seed_ids,
            entity_seed_max=limits.entity_seed_max,
            limit=limits.neighbor_quota + 1,
            min_shared=_ENTITY_MIN_SHARED,
            extra_names=(title_subject,) if title_subject else (),
            question_norm=normalize_entity_name(question),
        )
        state = _record_graph_state(state, seed_ids=seed_ids, names=names, rows=rows, limits=limits)
        if len(names) < _ENTITY_MIN_SHARED:
            return [], state, ()
        bridge = await _bridge_title_rows(
            repo,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            seed_ids=seed_ids,
            names=names,
            title_subject=title_subject,
            limit=min(20, limits.neighbor_quota),
        )
        rows = _merge_bridge_rows(rows, bridge)
        state = _record_graph_state(state, seed_ids=seed_ids, names=names, rows=rows, limits=limits)
        bridge_parent_ids = tuple(
            dict.fromkeys(str(row.get("parent_id") or "") for row in bridge if row.get("parent_id"))
        )
        return rows[: limits.neighbor_quota], state, bridge_parent_ids
    except Exception:
        log.warning("实体图邻居查询失败(降级空路)", exc_info=True)
        return [], replace(state, active=False, reason="error"), ()


class DocumentConflict(Exception):
    """同名并发上传唯一约束冲突(映射 409)。"""


class DocNotFound(Exception):
    """文档不存在或不在该租户(映射 404 同形)。"""


async def _embed_child_chunks(
    embedder: EmbeddingPort, child_texts: list[str]
) -> list[list[float] | None]:
    """按 _EMBED_BATCH 分批向量化子块正文;单批失败仅该批置空(降级纯全文路)。"""
    vectors: list[list[float] | None] = []
    # 按批循环(_embed_quietly 同款);单批失败仅该批降级
    for start in range(0, len(child_texts), _EMBED_BATCH):
        batch = child_texts[start : start + _EMBED_BATCH]
        try:
            got = await embedder.embed(batch)
            vectors.extend(got)
        except Exception:
            log.warning("文档 embedding 批次失败(该批降级纯全文路)", exc_info=True)
            vectors.extend([None] * len(batch))
    return vectors


async def _enrich_after_save(
    repo: SqlDocumentRepo,
    entity_extractor: EntityExtractorPort,
    *,
    tenant_id: str,
    doc_id: str,
) -> None:
    """落库后走 enrich 同一路径补抽实体;任何失败降级无实体,不阻断上传。"""
    # 实体行需要块 id,分块产物无 id
    try:
        await enrich_document(repo, entity_extractor, tenant_id=tenant_id, doc_id=doc_id)
    except DocNotFound:  # 防御:同事务刚落库的文档不该缺行
        log.warning("文档实体抽取跳过(文档行缺失)", exc_info=True)
    except Exception:  # 文档已落库成功,抽取编排任何失败不阻断上传
        log.warning("文档实体抽取失败(降级无实体,不阻断上传)", exc_info=True)


async def upload_document(
    repo: SqlDocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    doc_name: str,
    text: str,
    entity_extractor: EntityExtractorPort | None = None,
    enqueue_entities: bool = False,
    sentence_boundary: bool = False,
) -> tuple[str, int, bool]:
    """上传编排:分块→embedding(子块索引文本)→覆盖式落库(→实体抽取/登记)。

    返回 (doc_id, 块数, skipped);content_hash 相同 → skipped=True(幂等)。
    embedding 输入为 index_text(文档名+块正文),与全文 tsv 同源;content 列
    保持原文。embedding 失败降级:子块无向量落库(仅全文路可召回)。
    enqueue_entities=True 时与文档写入同事务登记后台作业(生产路径,上传
    不等抽取);entity_extractor 非空且未登记作业时同步抽取(测试/存量
    调用)。两者失败均降级该文档无实体,不阻断上传。
    """
    digest = hashlib.sha256(text.encode()).hexdigest()
    # 内容未变直接返回:不重排实体作业(失败终态的文档需走管理端补抽或回填脚本)
    existing = await repo.find_by_name(
        tenant_id=tenant_id, datasource_key=datasource_key, doc_name=doc_name
    )
    if existing is not None and existing["content_hash"] == digest:
        if enqueue_entities:
            try:
                # 只补缺失的作业行(已有 DONE/FAILED/RUNNING 不重排):抽取端点晚于
                # 首次上传开启时,这些文档否则永远不会被后台抽取
                await repo.ensure_entity_job(
                    tenant_id=tenant_id,
                    datasource_key=datasource_key,
                    document_id=str(existing["id"]),
                )
                await repo.commit()
            except Exception:
                log.warning("文档实体抽取作业补登记失败(该文档无后台抽取)", exc_info=True)
                await repo.rollback()
        return str(existing["id"]), 0, True
    chunks = chunk_document(doc_name, text, sentence_boundary=sentence_boundary)
    child_texts = [index_text(doc_name, str(c["content"])) for c in chunks if c["level"] == "CHILD"]
    vectors = await _embed_child_chunks(embedder, child_texts) if child_texts else []
    try:
        doc_id = await repo.replace_document(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            doc_name=doc_name,
            content_hash=digest,
            chunks=chunks,
            vectors=vectors,
            # 同步上传只有解析后文本、没有页级数据:显式清空页元数据,覆盖异步
            # 导入写出的页/解析档/版本(旧页随旧文档行 CASCADE 删除)
            pages=[],
            parse_profile=None,
            parser_version=None,
            page_count=0,
        )
        if enqueue_entities:
            try:
                # 与文档写入同事务:登记成功前索引就绪判定不会放行图路径
                await repo.enqueue_entity_job(
                    tenant_id=tenant_id,
                    datasource_key=datasource_key,
                    document_id=doc_id,
                )
            except Exception:
                log.warning("文档实体抽取作业登记失败(该文档无后台抽取)", exc_info=True)
        await repo.commit()
    except IntegrityError:
        await repo.rollback()  # 并发兜底
        raise DocumentConflict(doc_name) from None
    await build_document_profile(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        doc_id=doc_id,
        doc_name=doc_name,
        chunks=chunks,
    )
    if not enqueue_entities and entity_extractor is not None:
        await _enrich_after_save(repo, entity_extractor, tenant_id=tenant_id, doc_id=doc_id)
    return doc_id, len(chunks), False


def _group_parent_children(
    chunks: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """扁平分块行 → (父块, 子块列表) 分组(落库序父块紧跟其子块)。

    兼容两种行键:分块产物 level / DB 行 chunk_level。"""
    groups: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    parent: dict[str, Any] | None = None
    children: list[dict[str, Any]] = []
    for c in chunks:
        level = c.get("chunk_level") or c.get("level")
        if level == "PARENT":
            if parent is not None:
                groups.append((parent, children))
            parent = c
            children = []
        else:
            children.append(c)
    if parent is not None:
        groups.append((parent, children))
    return groups


def _dedupe_entity_rows(
    rows: list[tuple[str, str, str, str]],
) -> list[tuple[str, str, str, str]]:
    """同一 (子块, 规范名) 只保留角色更明确的一行(与邻居路角色权重同优先级)。"""
    deduped: dict[tuple[str, str], tuple[str, str, str, str]] = {}
    for row in rows:
        key = (row[0], row[2])
        kept = deduped.get(key)
        if kept is None or _ROLE_PRIORITY.get(row[3], 1) > _ROLE_PRIORITY.get(kept[3], 1):
            deduped[key] = row
    return list(deduped.values())


async def _collect_entity_rows(
    extractor: EntityExtractorPort, parent_content: str, children: list[dict[str, Any]]
) -> list[tuple[str, str, str, str]]:
    """单个父块的子块抽取并转为 (子块 id, 实体名, 规范化名, 角色) 行。

    兼容旧抽取器返回纯字符串(角色落 OTHER);超长名跳过。"""
    child_ids = [str(c["id"]) for c in children]
    child_texts = [str(c["content"]) for c in children]
    # 端口返回 (名, 角色) 元组或旧抽取器的纯字符串,按形态分流
    per_child = await extractor.extract(parent_content, child_texts)
    rows: list[tuple[str, str, str, str]] = []
    for cid, items in zip(child_ids, per_child, strict=True):
        for item in items:
            if isinstance(item, tuple):
                name, role = str(item[0]), normalize_entity_role(item[1])
            else:
                name, role = str(item), "OTHER"
            # 规范化收敛在服务层(抽取器已规范化,此处防御性兜底);
            # 法律后缀在此收敛,保证写入键与问句/种子键同一形态
            normalized = canonical_entity_name(name)
            if normalized and len(name) <= _ENTITY_NAME_MAX and len(normalized) <= _ENTITY_NAME_MAX:
                rows.append((cid, name, normalized, role))
    return _dedupe_entity_rows(rows)


async def _collect_all_entity_rows(
    extractor: EntityExtractorPort, chunks: list[dict[str, Any]]
) -> list[tuple[str, str, str, str]]:
    """按父块并发抽取并按父块顺序汇总行。

    并发上限取 doc_entity_parent_concurrency;任一父块失败即取消其余任务并抛出
    原异常(不留半抽取形态)。汇总按父块序号排序,保证落库行序确定。
    """
    groups = list(_group_parent_children(chunks))
    semaphore = asyncio.Semaphore(get_settings().doc_entity_parent_concurrency)

    async def _one(
        index: int, parent: dict[str, Any], children: list[dict[str, Any]]
    ) -> tuple[int, list[tuple[str, str, str, str]]]:
        async with semaphore:
            return index, await _collect_entity_rows(extractor, str(parent["content"]), children)

    tasks = [
        asyncio.create_task(_one(index, parent, children))
        for index, (parent, children) in enumerate(groups)
    ]
    try:
        results = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return [row for _, rows in sorted(results, key=lambda item: item[0]) for row in rows]


async def _extract_doc_entities(
    repo: SqlDocumentRepo,
    extractor: EntityExtractorPort,
    *,
    tenant_id: str,
    datasource_key: str,
    doc_id: str,
    chunks: list[dict[str, Any]],
    strict: bool = False,
) -> int:
    """父块批量抽取→子块粒度落库(覆盖式);失败降级该文档无实体。

    先全量抽取进内存、失败即中止,再单次落库——不会出现半抽取形态;
    每次出站留痕由抽取器承担(任务 doc_entity)。strict=True 时异常向上
    抛出(后台作业据此重试),false 时返回 0 由调用方按无实体降级。
    返回实体行数。"""
    try:
        rows = await _collect_all_entity_rows(extractor, chunks)
    except EntityExtractError as e:
        log.warning("文档实体抽取失败(降级无实体,reason=%s)", e.reason)
        if strict:
            raise
        return 0
    except Exception:
        log.warning("文档实体抽取失败(降级无实体)", exc_info=True)
        if strict:
            raise
        return 0
    try:
        # rows 为空也要走 replace_entities:它先 DELETE 再插入,否则「抽取成功但
        # 无实体」会留下旧索引并被就绪门禁放行,继续用过期锚点桥接。
        n = await repo.replace_entities(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_id=doc_id,
            rows=rows,
        )
        await repo.commit()
    except Exception:
        log.warning("文档实体落库失败(降级无实体)", exc_info=True)
        await repo.rollback()
        if strict:
            raise
        return 0
    else:
        return n


async def enrich_document(
    repo: SqlDocumentRepo,
    extractor: EntityExtractorPort,
    *,
    tenant_id: str,
    doc_id: str,
    strict: bool = False,
) -> int:
    """既有文档实体覆盖式补抽(先清后抽);文档不存在抛 DocNotFound。

    数据源取自文档行(与上传同源);抽取失败降级返回 0(可观测留痕),
    strict=True 时异常上抛(后台作业重试)。"""
    data = await repo.fetch_doc_for_enrich(tenant_id=tenant_id, doc_id=doc_id)
    if data is None:
        raise DocNotFound(doc_id)
    doc = data["doc"]
    chunks = data["chunks"]
    # 读事务到此结束:抽取是分钟级出站,不能整段占住池连接(并发后可达池上限)
    await repo.commit()
    return await _extract_doc_entities(
        repo,
        extractor,
        tenant_id=tenant_id,
        datasource_key=str(doc["datasource_key"]),
        doc_id=str(doc["id"]),
        chunks=chunks,
        strict=strict,
    )


def derive_citation_key(*, parent_id: str, doc_name: str) -> str:
    """稳定引用键(确定性派生;纯函数)。

    形态=可读前缀(文档名去扩展名)+ `-` + 定长哈希后缀(父块主键 SHA-256
    前 8 位十六进制)。同一父块任何一次召回派生结果恒定(与命中名次/路数/
    请求次序无关);由主键派生故改名/重切块不改变键(历史引用不腐坏)。
    后缀取 8 位(32bit):4 位(16bit)在 200 父块的文档上碰撞概率约 25%,
    碰撞会让下游按引用键建字典时静默丢证据。
    """
    hasher = hashlib.sha256(parent_id.encode("utf-8")).hexdigest()[:8].upper()
    prefix = re.sub(r"\.[^.]+$", "", doc_name).strip() or "文档"
    return f"{prefix}-{hasher}"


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
    repo: SqlDocumentRepo,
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


async def _query_entity_names(
    repo: SqlDocumentRepo,
    extractor: EntityExtractorPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    lexical_limit: int = _ENTITY_LEXICAL_LIMIT,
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


async def _bridge_needed(
    repo: SqlDocumentRepo,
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
        doc = str(hit.get("source_ref") or "").split(" §")[0]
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
    # 整批截掉(等于没提升),故按 top_k - 提升数收窄
    keep = max(min(keep_original, top_k - len(promoted)), 0)
    merged = [*parent_ids[:keep], *promoted]
    merged.extend(pid for pid in parent_ids[keep:] if pid not in merged)
    return list(dict.fromkeys(merged))[:top_k]


_QUOTED_SPAN = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”|「[^」\n]*」|『[^』\n]*』")
_ALNUM_TOKEN = re.compile(r"[A-Za-z0-9]{3,}")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")


def _locator_overlap_score(question: str, content: str) -> int:
    """问句定位词在候选父块中的命中分(引文段不计分,纯函数)。

    中文二字组只在连续汉字段内成组(引文删除处/字母数字边界不成组),
    与字母数字同用归一后的正文匹配——否则正文里隔一个标点的词组会漏计,
    而问句里跨字母数字边界拼出的二字组会错计。"""
    locator = _QUOTED_SPAN.sub(" ", question)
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
    repo: SqlDocumentRepo,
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


async def _recall_entity_graph(
    repo: SqlDocumentRepo,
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
        prefer_top_rank=bool(_QUOTED_SPAN.search(question)),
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
    return await _graph_neighbor_hits(
        repo,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        seed_ids=seed_ids,
        coverage=coverage,
        limits=limits,
        question=question,
    )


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


def _is_multihop_question(question: str) -> bool:
    """问句是否带多跳/并列线索(问句词面信号,不按语料特判)。

    「还/另」单字必须与枚举词同现才判多跳,否则会把「还款期限」「归还方式」
    「另一个人」这类单跳问句误判;英文线索按同一口径放行。
    """
    locator = _QUOTED_SPAN.sub(" ", question)
    if _MULTIHOP_CUE.search(locator) is not None:
        return True
    if _EN_MULTIHOP_CUE.search(locator) is not None:
        return True
    return _OTHER_CUE.search(locator) is not None and _ENUM_CUE.search(locator) is not None


async def _gated_neighbor_hits(
    repo: SqlDocumentRepo,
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
    # 多跳问句必然放行:先判定可省掉一次问句实体识别(LLM 出站)与一次 DB 覆盖判定
    if _is_multihop_question(question):
        bridge_needed = True
    else:
        names = await _query_entity_names(
            repo,
            extractor,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            question=question,
        )
        bridge_needed = len(names) >= _ENTITY_MIN_SHARED and await _bridge_needed(
            repo,
            names,
            [*vector_hits, *fulltext_hits],
            tenant_id=tenant_id,
            datasource_key=datasource_key,
        )
    if not bridge_needed:
        return [], EntityGraphState(active=False, reason="not_triggered", coverage={}), ()
    return await _recall_entity_graph(
        repo,
        vector_hits,
        fulltext_hits,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        limits=_ENTITY_GRAPH_LIMITS,
        question=question,
    )


async def _recall_paths(
    repo: SqlDocumentRepo,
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
    repo: SqlDocumentRepo,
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
            raw.append([])
            continue
        for hit in [*sub_paths.vector_hits, *sub_paths.fulltext_hits]:
            ref = str(hit.get("source_ref", ""))
            if ref:
                docs.add(ref.split(" §")[0])
                break
        _, _, sub_parent_ids = fuse_paths(
            sub_paths,
            fused_top=limits.parent_top_k * 2,
            parent_top_k=limits.parent_top_k * 2,
        )
        raw.append(sub_parent_ids)
    return raw, docs


async def _expand_subquery_parents(
    repo: SqlDocumentRepo,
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
    repo: SqlDocumentRepo,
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


async def _recall_with_decomposition(
    repo: SqlDocumentRepo,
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
        allow_same_doc_expansion=_is_multihop_question(question),
    )
    clause_vectors = vectors[1:] if subqueries else [paths.query_vector]
    return (
        replace(paths, cross_doc_hint=cross_doc),
        subqueries,
        sub_parent_lists,
        clause_vectors,
    )


async def _original_parent_ids(
    repo: SqlDocumentRepo,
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


async def _apply_entity_links(  # noqa: C901, PLR0912, PLR0915  # 候选/补检/计划单点编排
    repo: SqlDocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    clauses: list[str],
    clause_vectors: list[list[float] | None],
    parent_ids: list[str],
    top_k: int,
) -> tuple[list[str], dict[str, object] | None]:
    """子句实体链接 → 目标文档补充父块 → 检索计划;任何异常回退原序。"""
    # pylint: disable=too-many-locals,too-many-statements  # 候选/补检/计划单点编排
    plan: dict[str, object] = {"clauses": [], "rewritten_queries": []}
    try:
        parents = await repo.fetch_parents(tenant_id=tenant_id, parent_ids=parent_ids)
        covered = {str(p["document_id"]) for p in parents if p.get("document_id")}
        alias_rows = await repo.profile_aliases(tenant_id=tenant_id, datasource_key=datasource_key)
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
        links = select_links(
            clauses=clauses,
            aliases=aliases,
            profile_hits=hits_by_clause,
            covered_documents=covered,
        )
        link_parents: list[str] = []
        applied: set[str] = set()
        rewritten: list[str] = []
        overrides: dict[int, ClauseLink] = {}
        ordered = [link for link in links if link.source != "context"]
        ordered += [link for link in links if link.source == "context"]
        active_links = ordered[:MAX_LINKS]
        link_docs = list(dict.fromkeys(link.document_id for link in active_links))
        parent_rows = await repo.parents_for_documents(tenant_id=tenant_id, document_ids=link_docs)
        by_document: dict[str, list[tuple[str, str]]] = {}
        for row in parent_rows:
            by_document.setdefault(str(row["document_id"]), []).append(
                (str(row["id"]), str(row["content"]))
            )
        pronoun_targets = {link.document_id for link in links if link.source == "pronoun"}
        for link_pos, link in enumerate(active_links):
            candidates = by_document.get(link.document_id, [])
            if not candidates:
                continue
            phrase = lexical_parent_scores(link.text, candidates)
            phrase_map = dict(phrase)
            pid = ""
            # 画像答案实体被后续代词消费时,把“提及该实体”的兄弟候选并入证据包;
            # 两个候选都在同一文档内时保留多个,避免把真正桥接段落在二选一里丢掉。
            if (
                link.secondary_document_id
                and link.secondary_source != "exact"
                and link.secondary_document_id in pronoun_targets
            ):
                keys = [link.secondary_target_key, normalize_link_key(link.secondary_title)]
                mentions = [
                    (parent_id, content)
                    for parent_id, content in candidates
                    if mentions_target(content, *keys)
                ]
                if mentions:
                    # 稳定排序:同分保留目标文档内 seq 顺序
                    ranked = sorted(mentions, key=lambda item: -phrase_map.get(item[0], 0.0))
                    for parent_id, _content in ranked[:2]:
                        if parent_id not in parent_ids and parent_id not in link_parents:
                            link_parents.append(parent_id)
                    # 证据属于二级目标;plan 只投影主目标,不把它记为主目标 applied
                    continue
            if not pid:
                if len(link.target_key) <= 4:
                    # 短泛标题在单链问题里补画像锚点;多链问题不补,避免挤占原排序,
                    # 但仍允许后面的链接图回退用强短语证据补下一跳。
                    if len(active_links) == 1:
                        pid = candidates[0][0]
                elif phrase and phrase[0][1] >= 0.10:
                    pid = phrase[0][0]
                else:
                    vector = (
                        clause_vectors[link.index] if link.index < len(clause_vectors) else None
                    )
                    query = f"{link.text} {link.title}".strip()
                    if query not in rewritten:
                        rewritten.append(query)
                    try:
                        got = await embedder.embed([query])
                        vector = got[0] if got else vector
                    except Exception:
                        log.warning("实体锚定查询向量化失败(复用子句向量)", exc_info=True)
                    if vector is None:
                        continue
                    try:
                        rows = await repo.recall_parents_vector_in_documents(
                            tenant_id=tenant_id,
                            datasource_key=datasource_key,
                            document_ids=[link.document_id],
                            vector=vector,
                            per_doc=1,
                            limit=1,
                        )
                    except Exception:
                        log.warning("实体锚定目标召回失败(跳过该链接)", exc_info=True)
                        continue
                    pid = str(rows[0]["parent_id"]) if rows else ""
            if pid and pid not in parent_ids and pid not in link_parents:
                link_parents.append(pid)
                applied.add(link.document_id)
            # 弱画像目标且本子句在目标文档无父块证据时,沿前一跳目标的入库链接图
            # 找下一跳候选,用短语证据选父块(结构链接替代模型猜测)。
            weak_target = (
                link_pos > 0
                and link.document_id not in applied
                and link.source in ("profile", "context")
                and link.score < 0.65
            )
            if weak_target and (not phrase or phrase[0][1] < 0.10):
                prev_doc = str(active_links[link_pos - 1].document_id)
                graph_rows = await repo.links_for_documents(
                    tenant_id=tenant_id,
                    datasource_key=datasource_key,
                    document_ids=[prev_doc],
                )
                best: tuple[float, str, str] | None = None
                for raw_row in graph_rows:
                    graph_row = cast("dict[str, object]", raw_row)
                    target_title = str(graph_row.get("target_title") or "")
                    graph_doc = alias_map.get(normalize_link_key(target_title))
                    if not graph_doc:
                        graph_doc = alias_map.get(str(graph_row.get("target_key") or ""))
                    if not graph_doc or graph_doc == link.document_id:
                        continue
                    if graph_doc not in by_document:
                        more = await repo.parents_for_documents(
                            tenant_id=tenant_id, document_ids=[graph_doc]
                        )
                        by_document[graph_doc] = [
                            (str(item["id"]), str(item["content"])) for item in more
                        ]
                    graph_phrase = lexical_parent_scores(link.text, by_document[graph_doc])
                    if not graph_phrase or graph_phrase[0][1] < 0.10:
                        continue
                    parent_id, score = graph_phrase[0]
                    candidate = (score, graph_doc, parent_id)
                    if best is None or candidate > best:
                        best = candidate
                if best is not None:
                    score, graph_doc, parent_id = best
                    if parent_id not in link_parents:
                        # 已在池中也可能落在 top_k 之外;提升到链接父块确保最终可见。
                        link_parents.append(parent_id)
                        applied.add(graph_doc)
                        graph_title = alias_titles.get(graph_doc, "")
                        if graph_title:
                            overrides[link.index] = ClauseLink(
                                index=link.index,
                                text=link.text,
                                document_id=graph_doc,
                                title=graph_title,
                                target_key=normalize_link_key(graph_title),
                                source="graph",
                                score=score,
                            )
        parent_ids = merge_link_parent_ids(parent_ids, link_parents, top_k=top_k)
        by_index = {link.index: overrides.get(link.index, link) for link in links}
        plan["clauses"] = [
            (
                {**by_index[index].as_dict(), "applied": by_index[index].document_id in applied}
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
        plan["rewritten_queries"] = rewritten
        plan_clauses = cast("list[dict[str, object]]", plan["clauses"])
        if not any(bool(item.get("document_id")) for item in plan_clauses):
            return parent_ids, None
        return parent_ids, plan  # noqa: TRY300  # 成功产物与异常回退同点返回
    except Exception:
        # 与"无链接"成功路径同形态:计划仅在产生链接时返回
        log.warning("文档实体链接失败(保持原序)", exc_info=True)
        return parent_ids[:top_k], None


async def _recall_stage(
    repo: SqlDocumentRepo,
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
    paths, subqueries, sub_parent_lists, clause_vectors = await _recall_with_decomposition(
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
    if paths.neighbor_hits and _is_multihop_question(question):
        parent_ids = _promote_neighbor_parents(
            parent_ids, paths.neighbor_hits, top_k=limits.parent_top_k
        )
    parent_ids = merge_bridge_parent_ids(
        parent_ids,
        paths.bridge_parent_ids,
        top_k=limits.parent_top_k,
        keep_original=(2 if len(paths.bridge_parent_ids) >= limits.parent_top_k // 2 else 6),
    )
    if _is_multihop_question(question) and not subqueries:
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
    parent_ids, doc_plan = await _apply_entity_links(
        repo,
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
    repo: SqlDocumentRepo,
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
        key = derive_citation_key(parent_id=pid, doc_name=ref.split(" §")[0])
        out.append(
            {
                "citation_key": key,
                "source_ref": ref,
                "content": str(p["content"]),
            }
        )
    return out


async def retrieve_docs_with_plan(
    repo: SqlDocumentRepo,
    embedder: EmbeddingPort,
    *,
    tenant_id: str,
    datasource_key: str,
    question: str,
    reranker: RerankPort | None = None,
    entity_extractor: EntityExtractorPort | None = None,
) -> DocRetrieval:
    """检索并返回 doc_hints + 子句实体链接计划;失败降级空。"""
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
    except Exception:
        log.warning("文档检索失败(降级空)", exc_info=True)
        return DocRetrieval([])


async def retrieve_docs(
    repo: SqlDocumentRepo,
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
        doc_name = ref.split(" §")[0]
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
    repo: SqlDocumentRepo,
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
            graph["coverage"] = _coverage_with_ratios(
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

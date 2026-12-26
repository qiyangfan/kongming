"""document-rag 摄取面:上传分块落库、画像构建与实体抽取/补抽。

与 RagService 并列的独立函数集;检索面见 documents_retrieval(双通道隔离:
文档检索产物与 schema 通道互不混入)。
"""

import asyncio
import hashlib
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from kongming.config import get_settings
from kongming.rag.chunker import chunk_document, index_text
from kongming.rag.documents_linker import title_aliases
from kongming.rag.documents_recall import EntityGraphState
from kongming.rag.entity_extract import (
    EntityExtractError,
    EntityExtractorPort,
    canonical_entity_name,
    normalize_entity_name,
    normalize_entity_role,
)
from kongming.rag.entity_roles import ROLE_WEIGHTS, is_bridgeable_anchor
from kongming.rag.ports import (
    EMBED_BATCH_LIMIT,
    DocNotFound,
    DocumentConflict,
    DocumentRepo,
    EmbeddingPort,
    EntityGraphPort,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EntityGraphLimits:
    """实体图邻居路的上限(随代码固化,不做运行时配置)。"""

    seed_limit: int = 5
    entity_seed_max: int = 8
    # 邻居候选上限:200 与 40 在 NTSB/K8s/默认/multihop 四套题集(1,410 题)上逐字
    # 相同,取 40 降低主路被挤占与邻居查询成本;若某语料出现召回回落,回退到 200
    neighbor_quota: int = 40
    min_coverage: float = 0.3


ENTITY_GRAPH_LIMITS = EntityGraphLimits()
_PROFILE_CHARS = 800  # 画像只取文档名+首父块,控制一次额外 embedding 的输入体量
ENTITY_LEXICAL_LIMIT = 20  # 词法兜底实体名上限(防高频词刷爆 join 键集)
_ENTITY_NAME_MAX = 200  # 伴表 name/name_normalized 列宽;超限名跳过防整批落库失败
ENTITY_MIN_SHARED = 1  # 单个稀有锚点实体(运营商/注册号)即可构成跨文档桥接
_PROBE_NAME_LIMIT = 20  # 试跑观测里的锚点名/桥接文档条数上限(有界,防响应膨胀)
# 同一子块内归并键重复时保留角色更明确的一行(权重与邻居路 SQL 同源)
_ROLE_PRIORITY = ROLE_WEIGHTS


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
    repo: DocumentRepo,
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
    repo: DocumentRepo,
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


def coverage_with_ratios(counts: Mapping[str, int]) -> dict[str, int | float]:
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
    merged = coverage_with_ratios(coverage)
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
        doc = doc_name_from_ref(str(row.get("source_ref") or ""))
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
        doc = doc_name_from_ref(str(title.get("source_ref") or ""))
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
            doc_name_from_ref(str(row.get("source_ref") or ""))
            for row in rows
            if row.get("source_ref")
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


async def graph_neighbor_hits(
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

    只取种子块自身实体(不递归);邻居要求共享 ≥ENTITY_MIN_SHARED 个实体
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
            min_shared=ENTITY_MIN_SHARED,
            extra_names=(title_subject,) if title_subject else (),
            question_norm=normalize_entity_name(question),
        )
        state = _record_graph_state(state, seed_ids=seed_ids, names=names, rows=rows, limits=limits)
        if len(names) < ENTITY_MIN_SHARED:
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


# DocumentConflict / DocNotFound 单源在 ports.py;显式再导出保持既有 import 路径
__all__ = ["DocNotFound", "DocumentConflict"]


async def _embed_child_chunks(
    embedder: EmbeddingPort, child_texts: list[str]
) -> list[list[float] | None]:
    """按 EMBED_BATCH_LIMIT 分批向量化子块正文;单批失败仅该批置空(降级纯全文路)。"""
    vectors: list[list[float] | None] = []
    # 按批循环(_embed_quietly 同款);单批失败仅该批降级
    for start in range(0, len(child_texts), EMBED_BATCH_LIMIT):
        batch = child_texts[start : start + EMBED_BATCH_LIMIT]
        try:
            got = await embedder.embed(batch)
            vectors.extend(got)
        except Exception:
            log.warning("文档 embedding 批次失败(该批降级纯全文路)", exc_info=True)
            vectors.extend([None] * len(batch))
    return vectors


async def _enrich_after_save(
    repo: DocumentRepo,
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
    repo: DocumentRepo,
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
    # 同名冲突由仓储翻译成 DocumentConflict(事务已在 repo 内回滚),映射 409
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
    repo: DocumentRepo,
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
    repo: DocumentRepo,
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


def doc_name_from_ref(ref: str) -> str:
    """source_ref → 文档名:按「 §」章节分隔符取首段。

    「 §」是 source_ref 的隐式拼接契约(doc_upload.py 拒绝文档名自带,
    保反解恒可取回原名);取文档名的入口收此处单源。"""
    return ref.split(" §")[0]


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

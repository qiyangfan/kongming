"""评审修复的回归:空抽取清索引、种子不被泛锚点挤空、角色约束、重试退避、回收计数。"""

# pyright: reportPrivateUsage=false

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.rag import documents_repo_constants
from kongming.rag.documents_ingest import upload_document
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.entity_extract import EntityExtractError, normalize_entity_name
from kongming.rag.entity_jobs import process_next_entity_job
from tests.doc_helpers import FakeEmbedder
from tests.test_doc_entity_jobs import _FakeExtractor, _job_row, _tenant, _upload
from tests.test_doc_entity_recall import _first_child_id, _seed_entity


async def _entity_count(session: AsyncSession, doc_id: str) -> int:
    return int(
        (
            await session.execute(
                text("SELECT count(*) FROM rag.document_chunk_entities WHERE document_id=:d"),
                {"d": doc_id},
            )
        ).scalar_one()
    )


async def test_empty_extraction_clears_stale_entities(session: AsyncSession) -> None:
    """抽取成功但无实体时也要清旧索引:否则过期锚点继续桥接且门禁放行。"""
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    chunk_id = await _first_child_id(session, doc_id)
    await _seed_entity(
        session,
        chunk_id=chunk_id,
        tenant_id=tenant_id,
        datasource_key="default",
        name="ACME AIR",
        role="OPERATOR",
    )
    assert await _entity_count(session, doc_id) == 1

    extractor = _FakeExtractor(extract_plan=lambda _p, children: [[] for _ in children])
    assert await process_next_entity_job(extractor) is True
    row = await _job_row(session, doc_id)
    assert row["status"] == "DONE"
    assert int(row["entities"]) == 0
    assert await _entity_count(session, doc_id) == 0


async def test_seed_entities_not_squeezed_empty_by_junk(session: AsyncSession) -> None:
    """泛锚点(日期/附件号)排在前列时,分页取数仍要凑够可桥接锚点。"""
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    chunk_id = await _first_child_id(session, doc_id)
    # 填充文档让 df 上限的分母足够大(锚点只出现在种子文档,属稀有)
    for i in range(8):
        filler = await _upload(session, tenant_id, name=f"filler{i}.md")
        await _seed_entity(
            session,
            chunk_id=await _first_child_id(session, filler),
            tenant_id=tenant_id,
            datasource_key="default",
            name=f"FILLER AIR {i}",
            role="OPERATOR",
        )
    # 30 个日期锚点(seed_hits 相同,ASCII 序排在具体锚点之前)+ 2 个可桥接锚点
    for i in range(30):
        await _seed_entity(
            session,
            chunk_id=chunk_id,
            tenant_id=tenant_id,
            datasource_key="default",
            name=f"2026-01-{i:02d}",
            role="CONTRACT_ID",
        )
    for name in ("ACME AIR", "BETA AIR"):
        await _seed_entity(
            session,
            chunk_id=chunk_id,
            tenant_id=tenant_id,
            datasource_key="default",
            name=name,
            role="OPERATOR",
        )
    repo = SqlDocumentRepo(session)
    names = await repo._entities._fetch_seed_entities(  # pyright: ignore[reportPrivateUsage]
        tenant_id=tenant_id,
        datasource_key="default",
        chunk_ids=[chunk_id],
        limit=8,
    )
    assert "acme air" in names
    assert "beta air" in names


async def test_neighbor_ignores_non_anchor_roles(session: AsyncSession) -> None:
    """邻居 join 也要约束角色:OTHER/LOCATION 行不得构成桥接。"""
    tenant_id = await _tenant(session)
    seed_doc = await _upload(session, tenant_id, name="seed.md")
    other_doc = await _upload(session, tenant_id, name="other.md")
    seed_chunk = await _first_child_id(session, seed_doc)
    other_chunk = await _first_child_id(session, other_doc)
    await _seed_entity(
        session,
        chunk_id=seed_chunk,
        tenant_id=tenant_id,
        datasource_key="default",
        name="ACME AIR",
        role="OPERATOR",
    )
    # 另一文档只有 OTHER 角色的同名实体
    await _seed_entity(
        session,
        chunk_id=other_chunk,
        tenant_id=tenant_id,
        datasource_key="default",
        name="ACME AIR",
        role="OTHER",
    )
    repo = SqlDocumentRepo(session)
    _names, rows = await repo.neighbor_children(
        tenant_id=tenant_id,
        datasource_key="default",
        seed_ids=[seed_chunk],
        entity_seed_max=8,
        limit=20,
        min_shared=1,
    )
    assert rows == []


async def test_retry_backoff_blocks_immediate_reclaim(
    session: AsyncSession, monkeypatch: Any
) -> None:
    """失败回队后需等待退避窗口,避免限流时连打上游。"""
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    extractor = _FakeExtractor(error=True)
    assert await process_next_entity_job(extractor) is True
    assert (await _job_row(session, doc_id))["status"] == "QUEUED"
    # 缺省退避:立刻再领不到
    assert await process_next_entity_job(extractor) is False
    # 退避基数置 0 后可立即领取
    monkeypatch.setattr(documents_repo_constants, "ENTITY_RETRY_BACKOFF_SECONDS", 0)
    assert await process_next_entity_job(extractor) is True
    assert int((await _job_row(session, doc_id))["attempts"]) == 2


async def test_recover_running_decrements_attempts(session: AsyncSession) -> None:
    """启动回收回退一次 attempts:领取已 +1 但并未真正失败。"""
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    repo = SqlDocumentRepo(session)
    claimed = await repo.claim_entity_job()
    assert claimed is not None
    await repo.commit()
    assert int((await _job_row(session, doc_id))["attempts"]) == 1

    assert await repo.recover_running_entity_jobs() == 1
    await repo.commit()
    row = await _job_row(session, doc_id)
    assert row["status"] == "QUEUED"
    assert int(row["attempts"]) == 0


async def test_reclaim_stale_running_job(session: AsyncSession) -> None:
    """长时间停在 RUNNING 的作业被回收(阈值按分钟,测试里取 0 即全部回收)。"""
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    repo = SqlDocumentRepo(session)
    assert await repo.claim_entity_job() is not None
    await repo.commit()

    assert await repo.reclaim_stale_entity_jobs(stale_minutes=0) == 1
    await repo.commit()
    row = await _job_row(session, doc_id)
    assert row["status"] == "QUEUED"
    assert int(row["attempts"]) == 0


def test_non_retryable_error_shape() -> None:
    """不可重试标记随异常携带,作业层据此直接落终态。"""
    err = EntityExtractError("unavailable", "上游 HTTP 400", retryable=False)
    assert err.retryable is False
    assert EntityExtractError("unavailable", "x").retryable is True


async def test_reclaim_skips_jobs_running_in_process(session: AsyncSession) -> None:
    """进程内正在抽取的作业不参与陈旧回收:否则会被重领并发出第二次抽取。"""
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    repo = SqlDocumentRepo(session)
    assert await repo.claim_entity_job() is not None
    await repo.commit()

    assert await repo.reclaim_stale_entity_jobs(stale_minutes=0, live_ids=[doc_id]) == 0
    await repo.commit()
    assert (await _job_row(session, doc_id))["status"] == "RUNNING"


async def test_terminal_write_only_applies_to_running(session: AsyncSession) -> None:
    """终态写只改 RUNNING:作业被回收回队后,原 worker 的终态不得覆盖新一轮执行。"""
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    repo = SqlDocumentRepo(session)
    assert await repo.claim_entity_job() is not None
    await repo.commit()
    assert await repo.reclaim_stale_entity_jobs(stale_minutes=0) == 1
    await repo.commit()

    await repo.mark_entity_job_done(document_id=doc_id, entities=3)
    await repo.commit()
    row = await _job_row(session, doc_id)
    assert row["status"] == "QUEUED"
    assert int(row["entities"]) == 0


async def test_ensure_entity_job_only_when_datasource_never_extracted(
    session: AsyncSession,
) -> None:
    """补登记只救「抽取从未跑过」的数据源:已有实体行时一律不重排。

    隔离数据源:共用 default 会受其他用例留下的实体行影响。"""
    tenant_id = await _tenant(session)
    repo = SqlDocumentRepo(session)
    docs: list[str] = []
    for name in ("indexed.md", "fresh.md"):
        doc_id, _blocks, _skipped = await upload_document(
            repo,
            FakeEmbedder(),
            tenant_id=tenant_id,
            datasource_key="legacy",
            doc_name=name,
            text=f"# {name}\n\nACME 航空 2023 年事故调查报告。\n",
            enqueue_entities=True,
        )
        docs.append(doc_id)
    indexed, fresh = docs
    await repo.commit()
    for doc_id in docs:
        await repo.clear_entity_job(document_id=doc_id)
    await repo.commit()

    # 数据源整体无实体行:两份都补登记
    for doc_id in docs:
        await repo.ensure_entity_job(
            tenant_id=tenant_id, datasource_key="legacy", document_id=doc_id
        )
    await repo.commit()
    assert (await _job_row(session, fresh))["status"] == "QUEUED"

    # 数据源已有实体行后:不再补登记(抽过但没抽到的文档不重排)
    await _seed_entity(
        session,
        chunk_id=await _first_child_id(session, indexed),
        tenant_id=tenant_id,
        datasource_key="legacy",
        name="ACME AIR",
        role="OPERATOR",
    )
    await repo.clear_entity_job(document_id=fresh)
    await repo.commit()
    await repo.ensure_entity_job(tenant_id=tenant_id, datasource_key="legacy", document_id=fresh)
    await repo.commit()
    assert (
        await session.execute(
            text("SELECT count(*) FROM rag.document_entity_jobs WHERE document_id=:d"),
            {"d": fresh},
        )
    ).scalar_one() == 0


async def test_seed_entities_bridge_in_small_corpus(session: AsyncSession) -> None:
    """小语料(不足 8 份)也能桥接:df 阈值下限取最小桥接形态 2。"""
    tenant_id = await _tenant(session)
    seed_doc = await _upload(session, tenant_id, name="seed.md")
    other_doc = await _upload(session, tenant_id, name="other.md")
    for doc_id in (seed_doc, other_doc):
        await _seed_entity(
            session,
            chunk_id=await _first_child_id(session, doc_id),
            tenant_id=tenant_id,
            datasource_key="default",
            name="ACME AIR",
            role="OPERATOR",
        )
    repo = SqlDocumentRepo(session)
    names = await repo._entities._fetch_seed_entities(  # pyright: ignore[reportPrivateUsage]
        tenant_id=tenant_id,
        datasource_key="default",
        chunk_ids=[await _first_child_id(session, seed_doc)],
        limit=5,
    )
    assert "acme air" in names


async def test_title_bridge_respects_df_cap(session: AsyncSession) -> None:
    """标题主体桥与种子路同口径:出现在多数文档的泛主体不桥接。"""
    tenant_id = await _tenant(session)
    doc_ids = [await _upload(session, tenant_id, name=f"doc{i}.md") for i in range(8)]
    for doc_id in doc_ids:
        await _seed_entity(
            session,
            chunk_id=await _first_child_id(session, doc_id),
            tenant_id=tenant_id,
            datasource_key="default",
            name="GENERIC AIR",
            role="OPERATOR",
        )
    repo = SqlDocumentRepo(session)
    rows = await repo.title_bridge_children(
        tenant_id=tenant_id,
        datasource_key="default",
        seed_ids=[await _first_child_id(session, doc_ids[0])],
        name=normalize_entity_name("GENERIC AIR"),
        limit=10,
    )
    assert rows == []


def test_promote_neighbor_parents_keeps_promoted_for_small_top_k() -> None:
    """top_k ≤ keep_original 时提升项仍须入列(原实现会把它们整批截掉)。"""
    from kongming.rag.documents_retrieval import _promote_neighbor_parents

    parents = [f"p{i}" for i in range(10)]
    neighbors = [{"parent_id": "n1", "source_ref": "other.md §1"}]
    out = _promote_neighbor_parents(parents, neighbors, top_k=5)
    assert len(out) == 5
    assert out[0] == "p0"
    assert "n1" in out

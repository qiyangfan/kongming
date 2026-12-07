"""文档导入作业:状态机/租户隔离/并发冲突/源文件/原子替换。"""
# pyright: reportPrivateUsage=false

import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.seed import seed_all
from kongming.config import get_settings
from kongming.rag.chunker import chunk_document
from kongming.rag.document_imports import (
    CANCELLED,
    FAILED,
    QUEUED,
    RUNNING,
    SUCCEEDED,
    DocumentImportRepo,
    DocumentImportStorage,
    ImportConflict,
    apply_import_result,
    cleanup_expired_sources,
)
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.documents_service import upload_document
from tests.doc_helpers import FakeEmbedder, tid_default


def _job_args(tenant_id: str, *, doc_name: str = "import.md", **overrides: Any) -> dict[str, Any]:
    """作业创建参数基座;字段显式逐项,不靠隐式默认掩盖测试意图。"""
    args: dict[str, Any] = {
        "tenant_id": tenant_id,
        "datasource_key": "default",
        "doc_name": doc_name,
        "content_hash": "h" * 64,
        "mime": "application/pdf",
        "size_bytes": 123,
        "source_path": "source",
        "parser_profile": "auto",
        "created_by": str(uuid.uuid4()),
    }
    args.update(overrides)
    return args


async def _job(
    repo: DocumentImportRepo,
    tenant_id: str,
    *,
    doc_name: str = "import.md",
    **overrides: Any,
) -> dict[str, Any]:
    return await repo.create_job(**_job_args(tenant_id, doc_name=doc_name, **overrides))


async def test_create_scope_conflict_and_cancel(session: AsyncSession) -> None:
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    repo = DocumentImportRepo(session)
    job = await _job(repo, tid)
    assert job["status"] == QUEUED
    assert await repo.get_job(tenant_id=tid, datasource_key="default", job_id=job["id"])
    assert await repo.get_job(tenant_id=tid, datasource_key="other", job_id=job["id"]) is None
    assert (
        await repo.get_job(tenant_id=str(uuid.uuid4()), datasource_key="default", job_id=job["id"])
        is None
    )
    with pytest.raises(ImportConflict):
        await _job(repo, tid)
    assert await repo.cancel(tenant_id=tid, datasource_key="default", job_id=job["id"])
    assert await repo.status(job["id"]) == CANCELLED
    assert not await repo.cancel(tenant_id=tid, datasource_key="default", job_id=job["id"])
    # 终态不占活动唯一索引,同名可重新导入
    again = await _job(repo, tid)
    assert again["id"] != job["id"]
    await repo.set_vision_metadata(
        job_id=again["id"],
        provider="maas",
        model="qwen3.8-flash",
        parser_version="v1",
    )
    updated = await repo.get_job(tenant_id=tid, datasource_key="default", job_id=again["id"])
    assert updated is not None
    assert updated["provider"] == "maas"
    assert updated["model"] == "qwen3.8-flash"
    assert updated["parser_version"] == "v1"


async def test_claim_progress_transitions_and_recovery(session: AsyncSession) -> None:
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    repo = DocumentImportRepo(session)
    doc_id, _, _ = await upload_document(
        SqlDocumentRepo(session),
        FakeEmbedder(),
        tenant_id=tid,
        datasource_key="default",
        doc_name="success.md",
        text="# success\n\nok",
    )
    await session.commit()
    first = await _job(repo, tid, doc_name="a.md")
    second = await _job(repo, tid, doc_name="b.md")
    claimed_first = await repo.claim_next()
    claimed_second = await repo.claim_next()
    assert claimed_first is not None and claimed_second is not None
    assert {claimed_first["id"], claimed_second["id"]} == {first["id"], second["id"]}
    assert await repo.status(first["id"]) == RUNNING
    assert await repo.update_progress(job_id=first["id"], pages_total=3, pages_done=1)
    assert await repo.mark_succeeded(job_id=first["id"], document_id=doc_id)
    assert await repo.status(first["id"]) == SUCCEEDED
    assert not await repo.update_progress(job_id=first["id"], pages_total=3, pages_done=2)
    assert await repo.mark_failed(
        job_id=second["id"], error_code="PARSE_FAILED", error_message="bad page"
    )
    assert await repo.status(second["id"]) == FAILED
    assert not await repo.mark_failed(job_id=second["id"], error_code="X", error_message="terminal")
    third = await _job(repo, tid, doc_name="c.md")
    assert await repo.claim_next() is not None
    assert await repo.cancel(tenant_id=tid, datasource_key="other", job_id=third["id"]) is False
    assert await repo.status(third["id"]) == RUNNING
    assert await repo.recover_running() == 1
    assert await repo.status(third["id"]) == FAILED
    assert await repo.claim_next() is None


async def test_queued_without_source_not_claimable(session: AsyncSession) -> None:
    """创建作业与源文件落盘之间 worker 不得领取;启动收敛空路径 QUEUED。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    repo = DocumentImportRepo(session)
    job = await _job(repo, tid, doc_name="empty-source.md", source_path="")
    assert await repo.claim_next() is None
    assert await repo.claim_job(str(job["id"])) is None
    assert await repo.fail_queued_without_source() == 1
    row = await repo.get_job(tenant_id=tid, datasource_key="default", job_id=job["id"])
    assert row is not None and row["status"] == FAILED
    assert row["error_code"] == "SOURCE_MISSING"


async def test_reserve_pages_serializes_daily_budget(session: AsyncSession) -> None:
    """并发 worker 的日页预算检查+预占原子化,第二个作业不得越过上限。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    repo = DocumentImportRepo(session)
    first = await _job(repo, tid, doc_name="budget-a.md")
    second = await _job(repo, tid, doc_name="budget-b.md")
    assert await repo.claim_next() is not None
    assert await repo.claim_next() is not None
    assert await repo.reserve_pages(tenant_id=tid, job_id=str(first["id"]), page_count=1, limit=1)
    assert not await repo.reserve_pages(
        tenant_id=tid, job_id=str(second["id"]), page_count=1, limit=1
    )
    assert await repo.pages_used_today(tenant_id=tid) == 1


async def test_pages_used_today_includes_cancelled(session: AsyncSession) -> None:
    """取消作业已消耗的页仍计入租户日预算,防取消绕过成本上限。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    repo = DocumentImportRepo(session)
    job = await _job(repo, tid, doc_name="budget.md")
    assert await repo.claim_next() is not None
    assert await repo.update_progress(job_id=job["id"], pages_total=3, pages_done=1)
    assert await repo.cancel(tenant_id=tid, datasource_key="default", job_id=job["id"])
    assert await repo.pages_used_today(tenant_id=tid) == 3


async def test_delete_datasource_cancels_active_import(session: AsyncSession) -> None:
    """数据源删除把活动作业收敛为 CANCELLED,保留作业行供源文件保留期清理。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    repo = DocumentImportRepo(session)
    job = await _job(repo, tid, doc_name="ds.md")
    assert await repo.claim_next() is not None
    await SqlDocumentRepo(session).delete_by_datasource(tenant_id=tid, datasource_key="default")
    await session.commit()
    row = await repo.get_job(tenant_id=tid, datasource_key="default", job_id=job["id"])
    assert row is not None and row["status"] == CANCELLED
    assert row["error_code"] == "DATASOURCE_DELETED"


async def test_storage_paths_and_cleanup(session: AsyncSession, tmp_path: Path) -> None:
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    repo = DocumentImportRepo(session)
    storage = DocumentImportStorage(tmp_path)
    job = await _job(repo, tid, doc_name="storage.md")
    rel = await storage.save_source(tenant_id=tid, job_id=job["id"], data=b"source-bytes")
    assert rel == f"{tid}/{job['id']}/source"
    assert await storage.read_source(rel) == b"source-bytes"
    with pytest.raises(ValueError):
        await storage.read_source("../outside")
    await storage.delete_source(rel)
    with pytest.raises(FileNotFoundError):
        await storage.read_source(rel)

    job2 = await _job(repo, tid, doc_name="cleanup.md")
    rel2 = await storage.save_source(tenant_id=tid, job_id=job2["id"], data=b"x")
    await repo.set_source_path(job_id=job2["id"], source_path=rel2)
    await repo.mark_failed(job_id=job2["id"], error_code="E", error_message="x")
    assert await cleanup_expired_sources(repo, storage, retention_sec=-1) == 1
    with pytest.raises(FileNotFoundError):
        await storage.read_source(rel2)
    row = await repo.get_job(tenant_id=tid, datasource_key="default", job_id=job2["id"])
    assert row is not None and row["source_path"] == ""


async def test_atomic_replace_keeps_old_on_failure(session: AsyncSession) -> None:
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    repo = SqlDocumentRepo(session)
    embedder = FakeEmbedder()
    old_id, _, _ = await upload_document(
        repo,
        embedder,
        tenant_id=tid,
        datasource_key="default",
        doc_name="atomic.md",
        text="# atomic\n\nold content",
    )
    await repo.commit()
    old = (
        (
            await session.execute(
                text("SELECT id::text, content_hash FROM rag.documents WHERE doc_name='atomic.md'")
            )
        )
        .mappings()
        .one()
    )
    old_children = (
        await session.execute(
            text(
                "SELECT count(*) FROM rag.document_chunks"
                " WHERE document_id=:d AND chunk_level='CHILD'"
            ),
            {"d": old_id},
        )
    ).scalar_one()

    job = await _job(
        DocumentImportRepo(session),
        tid,
        doc_name="atomic.md",
        content_hash="n" * 64,
    )
    chunks = chunk_document("atomic.md", "# atomic\n\nnew content")
    vectors: list[list[float] | None] = [[0.1] * 2560 for c in chunks if c["level"] == "CHILD"]
    with pytest.raises(KeyError):
        await apply_import_result(
            repo,
            job=job,
            chunks=chunks,
            vectors=vectors,
            pages=[{}],
            parse_profile="auto",
            parser_version="v1",
        )
    still = (
        (
            await session.execute(
                text("SELECT id::text, content_hash FROM rag.documents WHERE doc_name='atomic.md'")
            )
        )
        .mappings()
        .one()
    )
    assert still["id"] == old["id"]
    assert still["content_hash"] == old["content_hash"]
    children = (
        await session.execute(
            text(
                "SELECT count(*) FROM rag.document_chunks"
                " WHERE document_id=:d AND chunk_level='CHILD'"
            ),
            {"d": old_id},
        )
    ).scalar_one()
    assert children == old_children

    pages: list[dict[str, object]] = [
        {
            "job_id": job["id"],
            "page_no": 1,
            "parser": "text",
            "status": "SUCCEEDED",
            "layout_json": {"blocks": []},
            "confidence": 0.9,
            "source_sha": "s" * 64,
        }
    ]
    new_id = await apply_import_result(
        repo,
        job=job,
        chunks=chunks,
        vectors=vectors,
        pages=pages,
        parse_profile="auto",
        parser_version="v1",
    )
    assert new_id != old_id
    doc = (
        (
            await session.execute(
                text(
                    "SELECT page_count, parse_profile, parser_version"
                    " FROM rag.documents WHERE id=:i"
                ),
                {"i": new_id},
            )
        )
        .mappings()
        .one()
    )
    assert doc["page_count"] == 1
    assert doc["parse_profile"] == "auto"
    assert doc["parser_version"] == "v1"
    page = (
        (
            await session.execute(
                text("SELECT page_no, parser FROM rag.document_pages WHERE document_id=:i"),
                {"i": new_id},
            )
        )
        .mappings()
        .one()
    )
    assert page["page_no"] == 1 and page["parser"] == "text"

    assert await repo.delete_document(doc_id=new_id, tenant_id=tid)
    await repo.commit()
    assert (
        await session.execute(
            text("SELECT count(*) FROM rag.document_pages WHERE document_id=:i"),
            {"i": new_id},
        )
    ).scalar_one() == 0
    job_row = await DocumentImportRepo(session).get_job(
        tenant_id=tid, datasource_key="default", job_id=job["id"]
    )
    assert job_row is not None and job_row["document_id"] is None


async def test_reclaim_stale_running_skips_live_and_fresh(session: AsyncSession) -> None:
    """停滞回收:长时间无进展的 RUNNING 收敛为 FAILED/INTERRUPTED;进程内活跃
    作业与近期有进展的作业不受影响;回收后同名可重新导入(活动唯一索引释放)。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    repo = DocumentImportRepo(session)
    stale = await _job(repo, tid, doc_name="stale.md")
    live = await _job(repo, tid, doc_name="live.md")
    fresh = await _job(repo, tid, doc_name="fresh.md")
    for job in (stale, live, fresh):
        assert await repo.claim_job(str(job["id"])) is not None
    await session.execute(
        text(
            "UPDATE rag.document_import_jobs SET updated_at = now() - interval '90 minutes'"
            " WHERE id = ANY(:ids)"
        ),
        {"ids": [stale["id"], live["id"]]},
    )
    await session.commit()

    reclaimed = await repo.reclaim_stale_running(stale_minutes=60, live_ids={str(live["id"])})
    assert reclaimed == [str(stale["id"])]
    row = await repo.get_job(tenant_id=tid, datasource_key="default", job_id=stale["id"])
    assert row is not None and row["status"] == FAILED
    assert row["error_code"] == "INTERRUPTED"
    assert row["finished_at"] is not None
    assert await repo.status(live["id"]) == RUNNING
    assert await repo.status(fresh["id"]) == RUNNING

    # 回收后同名不再占活动唯一索引
    again = await _job(repo, tid, doc_name="stale.md")
    assert again["id"] != stale["id"]


async def test_reclaim_stale_running_no_target_is_noop(session: AsyncSession) -> None:
    """无陈旧作业时零回收、零写入(正常轮次无副作用)。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    repo = DocumentImportRepo(session)
    job = await _job(repo, tid, doc_name="recent.md")
    assert await repo.claim_job(str(job["id"])) is not None
    assert await repo.reclaim_stale_running(stale_minutes=60) == []
    assert await repo.status(job["id"]) == RUNNING

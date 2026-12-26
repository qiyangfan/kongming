"""文档实体后台抽取作业:上传登记/索引就绪门控/失败重试终态。"""

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.seed import seed_all
from kongming.config import get_settings
from kongming.rag import documents_repo_constants
from kongming.rag.documents_ingest import upload_document
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.entity_extract import EntityExtractError, normalize_entity_name
from kongming.rag.entity_jobs import process_next_entity_job
from tests.doc_helpers import FakeEmbedder, tid_default


class _FakeExtractor:
    """脚本化抽取器(单测直连 worker;error=True 恒抛)。"""

    def __init__(
        self,
        *,
        extract_plan: Callable[[str, list[str]], list[list[Any]]] | None = None,
        error: bool = False,
    ) -> None:
        self.extract_plan = extract_plan
        self.error = error
        self.calls = 0

    async def extract(self, parent_text: str, child_texts: list[str]) -> list[list[Any]]:
        self.calls += 1
        if self.error:
            raise EntityExtractError("unavailable", "boom")
        if self.extract_plan is not None:
            return list(self.extract_plan(parent_text, child_texts))
        return [[] for _ in child_texts]

    async def query_entities(self, question: str, *, max_entities: int = 8) -> list[str]:
        return []


async def _tenant(session: AsyncSession) -> str:
    await seed_all(session, get_settings())
    return await tid_default(session)


async def _upload(session: AsyncSession, tenant_id: str, name: str = "job-doc.md") -> str:
    repo = SqlDocumentRepo(session)
    doc_id, _, _ = await upload_document(
        repo,
        FakeEmbedder(),
        tenant_id=tenant_id,
        datasource_key="default",
        doc_name=name,
        text=f"# {name}\n\nACME 航空 2023 年事故调查报告。\n",
        enqueue_entities=True,
    )
    await repo.commit()
    return doc_id


async def _seed_anchor(session: AsyncSession, doc_id: str, tenant_id: str, name: str) -> None:
    """直插一条 OPERATOR 锚点(模拟其他文档已建索引)。"""
    norm = normalize_entity_name(name)
    await session.execute(
        text(
            "INSERT INTO rag.document_chunk_entities"
            " (id, document_id, chunk_id, tenant_id, datasource_key, name, name_normalized,"
            "  role, name_tsv)"
            " SELECT gen_random_uuid(), c.document_id, c.id, :t, 'default', :n, :nn,"
            "  'OPERATOR', to_tsvector('simple', CAST(:nn AS varchar))"
            " FROM rag.document_chunks c"
            " WHERE c.document_id=:d AND c.chunk_level='CHILD' LIMIT 1"
        ),
        {"d": doc_id, "t": tenant_id, "n": name, "nn": norm},
    )
    await session.commit()


async def _job_row(session: AsyncSession, doc_id: str) -> dict[str, Any]:
    return dict(
        (
            await session.execute(
                text(
                    "SELECT status, attempts, entities, error"
                    " FROM rag.document_entity_jobs WHERE document_id=:d"
                ),
                {"d": doc_id},
            )
        )
        .mappings()
        .one()
    )


async def test_upload_enqueues_job_and_gate_waits_for_index(session: AsyncSession) -> None:
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    assert (await _job_row(session, doc_id))["status"] == "QUEUED"

    # 其他文档已有锚点,但本数据源作业未清空 → 图路径仍不就绪
    await _seed_anchor(session, doc_id, tenant_id, "OTHER AIR")
    repo = SqlDocumentRepo(session)
    assert await repo.entity_index_ready(tenant_id=tenant_id, datasource_key="default") is False

    extractor = _FakeExtractor(
        extract_plan=lambda _parent, children: [[("ACME 航空", "OPERATOR")] for _ in children]
    )
    assert await process_next_entity_job(extractor) is True
    row = await _job_row(session, doc_id)
    assert row["status"] == "DONE"
    assert int(row["entities"]) > 0
    assert row["error"] is None
    assert await repo.entity_index_ready(tenant_id=tenant_id, datasource_key="default") is True


async def test_failed_extraction_retries_then_failed(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    # 退避基数置 0:本用例验证重试次数语义,退避窗口另有专门用例
    monkeypatch.setattr(documents_repo_constants, "ENTITY_RETRY_BACKOFF_SECONDS", 0)
    extractor = _FakeExtractor(error=True)
    for attempt in (1, 2):
        assert await process_next_entity_job(extractor) is True
        row = await _job_row(session, doc_id)
        assert row["status"] == "QUEUED"
        assert int(row["attempts"]) == attempt
        assert "EntityExtractError" in str(row["error"])
    assert await process_next_entity_job(extractor) is True
    row = await _job_row(session, doc_id)
    assert row["status"] == "FAILED"
    assert int(row["attempts"]) == 3
    # 终态后不再领取
    assert await process_next_entity_job(extractor) is False


class _NonRetryableExtractor(_FakeExtractor):
    """上游 4xx 这类请求本身有问题的错误:重试无意义。"""

    async def extract(self, parent_text: str, child_texts: list[str]) -> list[list[Any]]:
        self.calls += 1
        raise EntityExtractError("unavailable", "上游 HTTP 400", retryable=False)


async def test_non_retryable_error_fails_without_retry(session: AsyncSession) -> None:
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    extractor = _NonRetryableExtractor()
    assert await process_next_entity_job(extractor) is True
    row = await _job_row(session, doc_id)
    assert row["status"] == "FAILED"
    assert int(row["attempts"]) == 1
    assert await process_next_entity_job(extractor) is False


async def test_idempotent_reupload_registers_missing_job(session: AsyncSession) -> None:
    """内容未变的重复上传补登记缺失的作业行(抽取端点晚于首次上传开启的存量文档)。

    隔离数据源:补登记只在「该数据源整体还没有实体行」时生效,共用 default
    会受其他用例留下的实体行影响。"""
    tenant_id = await _tenant(session)
    repo = SqlDocumentRepo(session)
    text = "# legacy.md\n\nACME 航空 2023 年事故调查报告。\n"
    doc_id, _blocks, _skipped = await upload_document(
        repo,
        FakeEmbedder(),
        tenant_id=tenant_id,
        datasource_key="legacy",
        doc_name="legacy.md",
        text=text,
        enqueue_entities=True,
    )
    await repo.commit()
    await repo.clear_entity_job(document_id=doc_id)
    await repo.commit()

    doc_id2, _blocks2, skipped = await upload_document(
        repo,
        FakeEmbedder(),
        tenant_id=tenant_id,
        datasource_key="legacy",
        doc_name="legacy.md",
        text=text,
        enqueue_entities=True,
    )
    await repo.commit()
    assert skipped is True and doc_id2 == doc_id
    assert (await _job_row(session, doc_id))["status"] == "QUEUED"


async def test_clear_entity_job_removes_queued_row(session: AsyncSession) -> None:
    """清作业只删未在执行的行(端点成功路径见 test_doc_entity_recall 的补抽用例)。"""
    tenant_id = await _tenant(session)
    doc_id = await _upload(session, tenant_id)
    repo = SqlDocumentRepo(session)
    await repo.clear_entity_job(document_id=doc_id)
    await repo.commit()
    assert (
        await session.execute(
            text("SELECT count(*) FROM rag.document_entity_jobs WHERE document_id=:d"),
            {"d": doc_id},
        )
    ).scalar_one() == 0
    # 作业清空且无锚点实体:索引仍未就绪
    assert await repo.entity_index_ready(tenant_id=tenant_id, datasource_key="default") is False

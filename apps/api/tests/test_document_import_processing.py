"""文档导入 worker:文本页处理、原子落库、幂等跳过。"""
# pyright: reportPrivateUsage=false

import hashlib
import io
import uuid
from pathlib import Path

import docx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.seed import seed_all
from kongming.config import get_settings
from kongming.db import get_sessionmaker
from kongming.rag import document_import_processing as proc
from kongming.rag.document_imports import DocumentImportRepo, DocumentImportStorage
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.documents_service import upload_document
from tests.test_doc_entity_recall import _FakeEmbedder, _tid_default


def _fake_rag_client(_redis: object) -> _FakeEmbedder:
    """embedding 客户端替身(类型显式,避免 setattr lambda 未收窄)。"""
    return _FakeEmbedder()


async def _job_with_source(
    session: AsyncSession, *, tenant_id: str, tmp_path: Path, doc_name: str, content: bytes
) -> str:
    """创建 QUEUED 作业并落源文件;返回 job_id。"""
    repo = DocumentImportRepo(session)
    job = await repo.create_job(
        tenant_id=tenant_id,
        datasource_key="default",
        doc_name=doc_name,
        content_hash=hashlib.sha256(content).hexdigest(),
        mime="text/plain",
        size_bytes=len(content),
        source_path="",
        parser_profile="auto",
        created_by=str(uuid.uuid4()),
    )
    storage = DocumentImportStorage(tmp_path)
    rel = await storage.save_source(tenant_id=tenant_id, job_id=job["id"], data=content)
    await repo.set_source_path(job_id=job["id"], source_path=rel)
    return str(job["id"])


async def test_process_text_job_and_idempotent_skip(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_all(session, get_settings())
    tid = await _tid_default(session)
    settings = get_settings().model_copy(
        update={
            "doc_import_storage_dir": str(tmp_path),
            "doc_import_max_pages": 10,
        }
    )
    monkeypatch.setattr(proc, "get_settings", lambda: settings)

    def _fake_rag_client(_redis: object) -> _FakeEmbedder:
        return _FakeEmbedder()

    monkeypatch.setattr(proc, "get_agent_rag_client", _fake_rag_client)
    content = "第一段内容。\n\n第二段内容。\n".encode()
    job_id = await _job_with_source(
        session, tenant_id=tid, tmp_path=tmp_path, doc_name="worker.txt", content=content
    )
    await proc.process_import_job(job_id)
    row = await DocumentImportRepo(session).get_job(
        tenant_id=tid, datasource_key="default", job_id=job_id
    )
    assert row is not None
    assert row["status"] == "SUCCEEDED", (row["error_code"], row["error_message"])
    doc_id = str(row["document_id"])
    assert row["provider"] == "agent" and row["parser_version"] == "page-v1"
    doc = (
        (
            await session.execute(
                text(
                    "SELECT page_count, parse_profile, parser_version"
                    " FROM rag.documents WHERE id=:i"
                ),
                {"i": doc_id},
            )
        )
        .mappings()
        .one()
    )
    assert doc["page_count"] == 1 and doc["parse_profile"] == "auto"
    assert doc["parser_version"] == "page-v1"
    pages = (
        await session.execute(
            text("SELECT count(*) FROM rag.document_pages WHERE document_id=:i"), {"i": doc_id}
        )
    ).scalar_one()
    assert pages == 1
    child = (
        (
            await session.execute(
                text(
                    "SELECT page_start, source_ref FROM rag.document_chunks"
                    " WHERE document_id=:i AND chunk_level='CHILD' LIMIT 1"
                ),
                {"i": doc_id},
            )
        )
        .mappings()
        .one()
    )
    assert child["page_start"] == 1 and "§p1" in child["source_ref"]

    # 相同 content_hash + 同解析档/版本:第二个作业直接成功，不再替换文档
    job_id2 = await _job_with_source(
        session, tenant_id=tid, tmp_path=tmp_path, doc_name="worker.txt", content=content
    )
    await proc.process_import_job(job_id2)
    row2 = await DocumentImportRepo(session).get_job(
        tenant_id=tid, datasource_key="default", job_id=job_id2
    )
    assert row2 is not None and row2["status"] == "SUCCEEDED"
    assert str(row2["document_id"]) == doc_id
    count = (
        await session.execute(
            text("SELECT count(*) FROM rag.documents WHERE doc_name='worker.txt'")
        )
    ).scalar_one()
    assert count == 1


def _docx_bytes() -> bytes:
    """最小 DOCX:一段正文+一张两行价目表。"""
    document = docx.Document()
    document.add_paragraph("设备价目说明")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "名称"
    table.cell(0, 1).text = "数量"
    row = table.add_row().cells
    row[0].text = "苹果"
    row[1].text = "3"
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


async def test_process_docx_job_extracts_text(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DOCX 走旧解析器抽文本/表格,不再按 UTF-8 原文解码。"""
    await seed_all(session, get_settings())
    tid = await _tid_default(session)
    settings = get_settings().model_copy(update={"doc_import_storage_dir": str(tmp_path)})
    monkeypatch.setattr(proc, "get_settings", lambda: settings)
    monkeypatch.setattr(proc, "get_agent_rag_client", _fake_rag_client)
    content = _docx_bytes()
    job_id = await _job_with_source(
        session, tenant_id=tid, tmp_path=tmp_path, doc_name="worker.docx", content=content
    )
    await proc.process_import_job(job_id)
    row = await DocumentImportRepo(session).get_job(
        tenant_id=tid, datasource_key="default", job_id=job_id
    )
    assert row is not None and row["status"] == "SUCCEEDED", (row or {}).get("error_message")
    parent = (
        await session.execute(
            text(
                "SELECT content FROM rag.document_chunks"
                " WHERE document_id=:i AND chunk_level='PARENT'"
            ),
            {"i": str(row["document_id"])},
        )
    ).scalar_one()
    assert "设备价目说明" in parent
    assert "名称 | 数量" in parent and "苹果 | 3" in parent


async def test_process_next_import_claims_queued_job(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """worker 队列入口领取 QUEUED 作业;无作业返回 False。"""
    await seed_all(session, get_settings())
    tid = await _tid_default(session)
    settings = get_settings().model_copy(update={"doc_import_storage_dir": str(tmp_path)})
    monkeypatch.setattr(proc, "get_settings", lambda: settings)
    monkeypatch.setattr(proc, "get_agent_rag_client", _fake_rag_client)
    job_id = await _job_with_source(
        session,
        tenant_id=tid,
        tmp_path=tmp_path,
        doc_name="queue.txt",
        content=b"queued content\n",
    )
    assert await proc.process_next_import() is True
    row = await DocumentImportRepo(session).get_job(
        tenant_id=tid, datasource_key="default", job_id=job_id
    )
    assert row is not None and row["status"] == "SUCCEEDED"
    assert await proc.process_next_import() is False


async def test_cancel_during_embedding_keeps_old_document(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取消后不替换同名旧文档(取消检查与原子提交共同保证)。"""
    await seed_all(session, get_settings())
    tid = await _tid_default(session)
    settings = get_settings().model_copy(update={"doc_import_storage_dir": str(tmp_path)})
    monkeypatch.setattr(proc, "get_settings", lambda: settings)
    old_text = "旧版本内容。"
    await upload_document(
        SqlDocumentRepo(session),
        _FakeEmbedder(),
        tenant_id=tid,
        datasource_key="default",
        doc_name="cancel.md",
        text=old_text,
    )
    await session.commit()
    job_id = await _job_with_source(
        session,
        tenant_id=tid,
        tmp_path=tmp_path,
        doc_name="cancel.md",
        content="新版本内容。".encode(),
    )

    async def _cancel_then_embed(
        chunks: list[dict[str, object]], *, doc_name: str
    ) -> list[list[float] | None]:
        async with get_sessionmaker()() as s:
            await DocumentImportRepo(s).cancel(
                tenant_id=tid, datasource_key="default", job_id=job_id
            )
        return [[0.1] * 2560 for c in chunks if c["level"] == "CHILD"]

    monkeypatch.setattr(proc, "_embed_children", _cancel_then_embed)
    await proc.process_import_job(job_id)
    row = await DocumentImportRepo(session).get_job(
        tenant_id=tid, datasource_key="default", job_id=job_id
    )
    assert row is not None and row["status"] == "CANCELLED"
    doc = await SqlDocumentRepo(session).find_by_name(
        tenant_id=tid, datasource_key="default", doc_name="cancel.md"
    )
    assert doc is not None
    assert str(doc["content_hash"]) == hashlib.sha256(old_text.encode()).hexdigest()
    content = (
        await session.execute(
            text(
                "SELECT content FROM rag.document_chunks"
                " WHERE document_id=:i AND chunk_level='PARENT'"
            ),
            {"i": str(doc["id"])},
        )
    ).scalar_one()
    assert "旧版本内容" in content and "新版本内容" not in content

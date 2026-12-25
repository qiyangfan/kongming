"""文档异步导入 API:创建/查询/列表/取消;处理由有界 worker 领取。"""
# pyright: reportPrivateUsage=false

import contextlib
import hashlib
import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.deps import CurrentUser, require_perm
from kongming.config import get_settings
from kongming.datasource.models import DEFAULT_DATASOURCE_KEY
from kongming.db import get_session
from kongming.rag.dependencies import get_rag_service_dep
from kongming.rag.doc_scope import assert_doc_datasource, doc_tenant
from kongming.rag.doc_upload import read_doc_upload
from kongming.rag.document_imports import (
    PARSER_PROFILES,
    DocumentImportRepo,
    DocumentImportStorage,
    ImportConflict,
)

router = APIRouter(prefix="/system/document", tags=["document"])


class ImportCreatedOut(BaseModel):
    """创建响应:作业排队,客户端轮询 job。"""

    job_id: str
    status: str = "QUEUED"


class ImportJobOut(BaseModel):
    """作业可见面(不返回 source_path 等本机存储细节)。"""

    id: str
    doc_name: str
    status: str
    parser_profile: str
    pages_total: int
    pages_done: int
    error_code: str | None = None
    error_message: str | None = None
    document_id: str | None = None
    provider: str | None = None
    model: str | None = None
    parser_version: str | None = None
    created_at: str
    updated_at: str
    finished_at: str | None = None


def _job_out(row: dict[str, Any]) -> ImportJobOut:
    """行→响应;日期统一 ISO 文本。"""
    return ImportJobOut(
        id=str(row["id"]),
        doc_name=str(row["doc_name"]),
        status=str(row["status"]),
        parser_profile=str(row["parser_profile"]),
        pages_total=int(row["pages_total"] or 0),
        pages_done=int(row["pages_done"] or 0),
        error_code=row.get("error_code"),
        error_message=row.get("error_message"),
        document_id=str(row["document_id"]) if row.get("document_id") else None,
        provider=row.get("provider"),
        model=row.get("model"),
        parser_version=row.get("parser_version"),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        finished_at=str(row["finished_at"]) if row.get("finished_at") else None,
    )


def _job_id_or_404(job_id: str) -> str:
    """路径参数先做 UUID 校验,畸形标识与不存在同形 404(不进 SQL 报错)。"""
    try:
        return str(uuid.UUID(job_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="NOT_FOUND") from None


@router.post("/imports", response_model=ImportCreatedOut, status_code=202)
async def create_import(  # pylint: disable=too-many-locals  # 请求字段与校验逐项对应
    file: Annotated[UploadFile, File()],
    datasource_key: Annotated[str, Form(pattern=r"^[a-z][a-z0-9_]{1,63}$")],
    user: CurrentUser,
    _: Annotated[None, Depends(require_perm("system:document:manage"))],
    session: Annotated[AsyncSession, Depends(get_session)],
    parse_profile: Annotated[str, Form()] = "auto",
    x_tenant_id: Annotated[str | None, Header()] = None,
) -> ImportCreatedOut:
    """创建异步导入作业:源文件先落盘,由 worker 领取;旧上传不受影响。"""
    settings = get_settings()
    if not settings.doc_import_enabled:
        raise HTTPException(status_code=400, detail="DOC_IMPORT_DISABLED") from None
    if parse_profile not in PARSER_PROFILES:
        raise HTTPException(status_code=400, detail="INVALID_PARSE_PROFILE") from None
    # 先复核租户绑定与数据源,再读满文件(与同步上传同序;避免未授权先吃内存)
    svc = get_rag_service_dep(session)
    tid = await doc_tenant(session, svc, user.user_id, x_tenant_id)
    await assert_doc_datasource(session, tenant_id=tid, datasource_key=datasource_key)
    doc_name, content = await read_doc_upload(file, max_bytes=settings.doc_import_max_bytes)
    repo = DocumentImportRepo(session)
    try:
        job = await repo.create_job(
            tenant_id=tid,
            datasource_key=datasource_key,
            doc_name=doc_name,
            content_hash=hashlib.sha256(content).hexdigest(),
            mime=(file.content_type or "application/octet-stream")[:128],
            size_bytes=len(content),
            source_path="",
            parser_profile=parse_profile,
            created_by=user.user_id,
        )
    except ImportConflict:
        raise HTTPException(status_code=409, detail="同一文档已有导入作业") from None
    job_id = str(job["id"])
    storage = DocumentImportStorage(Path(settings.doc_import_storage_dir))
    rel: str | None = None
    try:
        rel = await storage.save_source(tenant_id=tid, job_id=job_id, data=content)
        await repo.set_source_path(job_id=job_id, source_path=rel)
    except (OSError, ValueError):
        if rel is not None:
            with contextlib.suppress(OSError, ValueError):
                await storage.delete_source(rel)
        await repo.mark_failed(
            job_id=job_id, error_code="SOURCE_WRITE_FAILED", error_message="源文件落盘失败"
        )
        raise HTTPException(status_code=500, detail="SOURCE_WRITE_FAILED") from None
    return ImportCreatedOut(job_id=job_id)


@router.get("/imports", response_model=list[ImportJobOut])
async def list_imports(
    user: CurrentUser,
    _: Annotated[None, Depends(require_perm("system:document:manage"))],
    session: Annotated[AsyncSession, Depends(get_session)],
    datasource_key: str = DEFAULT_DATASOURCE_KEY,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    x_tenant_id: Annotated[str | None, Header()] = None,
) -> list[ImportJobOut]:
    """按数据源列作业(管理台轮询列表);越界分页参数按 422 拒绝,不静默钳制。"""
    svc = get_rag_service_dep(session)
    tid = await doc_tenant(session, svc, user.user_id, x_tenant_id)
    await assert_doc_datasource(session, tenant_id=tid, datasource_key=datasource_key)
    rows = await DocumentImportRepo(session).list_jobs(
        tenant_id=tid,
        datasource_key=datasource_key,
        limit=limit,
        offset=offset,
    )
    return [_job_out(r) for r in rows]


@router.get("/imports/{job_id}", response_model=ImportJobOut)
async def get_import(
    job_id: str,
    user: CurrentUser,
    _: Annotated[None, Depends(require_perm("system:document:manage"))],
    session: Annotated[AsyncSession, Depends(get_session)],
    datasource_key: str = DEFAULT_DATASOURCE_KEY,
    x_tenant_id: Annotated[str | None, Header()] = None,
) -> ImportJobOut:
    """读取作业状态;跨租户/数据源同形 404。"""
    job_id = _job_id_or_404(job_id)
    svc = get_rag_service_dep(session)
    tid = await doc_tenant(session, svc, user.user_id, x_tenant_id)
    await assert_doc_datasource(session, tenant_id=tid, datasource_key=datasource_key)
    row = await DocumentImportRepo(session).get_job(
        tenant_id=tid, datasource_key=datasource_key, job_id=job_id
    )
    if row is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND") from None
    return _job_out(row)


@router.post("/imports/{job_id}/cancel", response_model=ImportJobOut)
async def cancel_import(
    job_id: str,
    user: CurrentUser,
    _: Annotated[None, Depends(require_perm("system:document:manage"))],
    session: Annotated[AsyncSession, Depends(get_session)],
    datasource_key: str = DEFAULT_DATASOURCE_KEY,
    x_tenant_id: Annotated[str | None, Header()] = None,
) -> ImportJobOut:
    """取消 QUEUED/RUNNING 作业;终态/越界返回 404 同形。"""
    job_id = _job_id_or_404(job_id)
    svc = get_rag_service_dep(session)
    tid = await doc_tenant(session, svc, user.user_id, x_tenant_id)
    await assert_doc_datasource(session, tenant_id=tid, datasource_key=datasource_key)
    repo = DocumentImportRepo(session)
    if not await repo.cancel(tenant_id=tid, datasource_key=datasource_key, job_id=job_id):
        raise HTTPException(status_code=404, detail="NOT_FOUND") from None
    row = await repo.get_job(tenant_id=tid, datasource_key=datasource_key, job_id=job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND") from None
    return _job_out(row)


@router.post("/imports/{job_id}/retry", response_model=ImportCreatedOut, status_code=202)
async def retry_import(
    job_id: str,
    user: CurrentUser,
    _: Annotated[None, Depends(require_perm("system:document:manage"))],
    session: Annotated[AsyncSession, Depends(get_session)],
    datasource_key: str = DEFAULT_DATASOURCE_KEY,
    x_tenant_id: Annotated[str | None, Header()] = None,
) -> ImportCreatedOut:
    """失败/取消作业重试:复用保留源文件，创建新作业。"""
    settings = get_settings()
    if not settings.doc_import_enabled:
        raise HTTPException(status_code=400, detail="DOC_IMPORT_DISABLED") from None
    job_id = _job_id_or_404(job_id)
    svc = get_rag_service_dep(session)
    tid = await doc_tenant(session, svc, user.user_id, x_tenant_id)
    await assert_doc_datasource(session, tenant_id=tid, datasource_key=datasource_key)
    repo = DocumentImportRepo(session)
    old = await repo.get_job(tenant_id=tid, datasource_key=datasource_key, job_id=job_id)
    if old is None:
        raise HTTPException(status_code=404, detail="NOT_FOUND") from None
    if old["status"] not in ("FAILED", "CANCELLED"):
        raise HTTPException(status_code=409, detail="IMPORT_NOT_TERMINAL") from None
    storage = DocumentImportStorage(Path(settings.doc_import_storage_dir))
    try:
        content = await storage.read_source(str(old["source_path"]))
    except (OSError, ValueError, FileNotFoundError):
        raise HTTPException(status_code=400, detail="SOURCE_MISSING") from None
    try:
        new = await repo.create_job(
            tenant_id=tid,
            datasource_key=datasource_key,
            doc_name=str(old["doc_name"]),
            content_hash=str(old["content_hash"]),
            mime=str(old["mime"]),
            size_bytes=int(old["size_bytes"]),
            source_path="",
            parser_profile=str(old["parser_profile"]),
            created_by=user.user_id,
        )
    except ImportConflict:
        raise HTTPException(status_code=409, detail="同一文档已有导入作业") from None
    new_id = str(new["id"])
    rel: str | None = None
    try:
        rel = await storage.save_source(tenant_id=tid, job_id=new_id, data=content)
        await repo.set_source_path(job_id=new_id, source_path=rel)
    except (OSError, ValueError):
        if rel is not None:
            with contextlib.suppress(OSError, ValueError):
                await storage.delete_source(rel)
        await repo.mark_failed(
            job_id=new_id, error_code="SOURCE_WRITE_FAILED", error_message="源文件落盘失败"
        )
        raise HTTPException(status_code=500, detail="SOURCE_WRITE_FAILED") from None
    return ImportCreatedOut(job_id=new_id)

"""文档导入 worker:PDF/文本逐页路由→视觉/文本页→分块/embedding→原子落库。"""

import asyncio
import base64
import hashlib
import logging
import shutil
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any, Literal, cast

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.config import get_settings
from kongming.db import get_sessionmaker
from kongming.rag.agent_callback import get_agent_rag_client
from kongming.rag.chunker import index_text
from kongming.rag.docparse import parse_to_text
from kongming.rag.document_imports import (
    CANCELLED,
    PAGE_PARSER_VERSION,
    DocumentImportRepo,
    DocumentImportStorage,
    apply_import_result,
)
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.models import UnsupportedFileType
from kongming.rag.page_chunks import build_page_chunks
from kongming.rag.page_routing import route_page
from kongming.redis_client import get_redis

log = logging.getLogger(__name__)

_PAGE_DPI = 150
_EMBED_BATCH = 64

# 进程内正在处理的作业 id:停滞回收据此排除,避免误杀长时间无进展更新的正常作业
_live_job_ids: set[str] = set()


def live_import_job_ids() -> frozenset[str]:
    """进程内正在处理的导入作业 id(停滞回收的排除集)。"""
    return frozenset(_live_job_ids)


class ImportProcessingError(Exception):
    """单作业失败(可诊断错误码;消息不含原文/页图)。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ImportCancelled(Exception):
    """运行中被取消;不覆盖终态 CANCELLED。"""


ProgressCallback = Callable[[int, int], Awaitable[bool]]
PreflightCallback = Callable[[int], Awaitable[None]]


class VisionPageClient:
    """agent `/internal/document/vision-page` 客户端(内部令牌,无 DB)。"""

    def __init__(self) -> None:
        settings = get_settings()
        self._base = settings.agent_base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            trust_env=False,
            base_url=self._base,
            timeout=120.0,
            headers={"X-Internal-Token": settings.internal_token or ""},
        )

    async def extract(self, *, page_no: int, mime: str, data: bytes) -> dict[str, Any]:
        """单页抽取;非 200/页号不符/结构缺失显式失败。"""
        payload = {
            "page_no": page_no,
            "mime": mime,
            "image_base64": base64.b64encode(data).decode(),
        }
        try:
            resp = await self._client.post("/internal/document/vision-page", json=payload)
        except httpx.HTTPError as e:
            raise ImportProcessingError("VISION_UNAVAILABLE", "视觉服务不可达") from e
        if resp.status_code != 200:
            detail = ""
            try:
                body = resp.json()
                detail = str(body.get("detail") or "")
            except ValueError:
                pass
            raise ImportProcessingError(
                f"VISION_{resp.status_code}",
                f"视觉页失败({detail or resp.status_code})",
            )
        try:
            body = resp.json()
        except ValueError as e:
            raise ImportProcessingError("VISION_INVALID_JSON", "视觉页响应非 JSON") from e
        if int(body.get("page_no") or 0) != page_no or not isinstance(body.get("blocks"), list):
            raise ImportProcessingError("VISION_INVALID_PAGE", "视觉页响应页号/块结构不符")
        return cast("dict[str, Any]", body)

    async def aclose(self) -> None:
        await self._client.aclose()


def _text_blocks(text: str) -> list[dict[str, Any]]:
    """文本页转段落块(空行分段;保留原文,不做标题猜测)。"""
    parts = [p.strip() for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]
    return [{"type": "paragraph", "text": p} for p in parts] or [
        {"type": "paragraph", "text": text.strip()}
    ]


def _pdf_texts(path: Path) -> list[str]:
    """pypdf 逐页取文本层;页数由 reader 决定。"""
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
        return [(page.extract_text() or "") for page in reader.pages]
    except Exception as e:
        raise ImportProcessingError("PDF_PARSE_FAILED", "PDF 解析失败") from e


async def _text_source(path: Path, doc_name: str) -> str:
    """文本/DOCX 源文件→纯文本(与旧上传同一解析器,零视觉调用)。"""
    try:
        content = await asyncio.to_thread(path.read_bytes)
        return await asyncio.to_thread(parse_to_text, content, doc_name)
    except UnsupportedFileType as e:
        raise ImportProcessingError("PARSE_FAILED", str(e)) from e
    except OSError as e:
        raise ImportProcessingError("SOURCE_MISSING", "源文件不存在") from e


def _render_pdf(path: Path, out_dir: Path, *, page_count: int) -> list[Path]:
    """pdftoppm 渲染全部页为 PNG;缺失/失败显式失败。"""
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm is None:
        raise ImportProcessingError("PDF_RENDER_UNAVAILABLE", "缺少 pdftoppm")
    prefix = out_dir / "page"
    try:
        subprocess.run(  # noqa: S603  # 固定参数 list,无 shell
            [
                pdftoppm,
                "-png",
                "-r",
                str(_PAGE_DPI),
                "-f",
                "1",
                "-l",
                str(page_count),
                str(path),
                str(prefix),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise ImportProcessingError("PDF_RENDER_FAILED", "PDF 渲染失败") from e

    def _order(p: Path) -> int:
        try:
            return int(p.stem.rsplit("-", 1)[1])
        except (IndexError, ValueError):
            return 0

    images = sorted(out_dir.glob("page-*.png"), key=_order)
    if len(images) != page_count:
        raise ImportProcessingError("PDF_RENDER_FAILED", "渲染页数与文档不符")
    return images


def _extension(doc_name: str) -> str:
    return Path(doc_name).suffix.lower()


async def process_pages(  # pylint: disable=too-many-locals  # 页输入/路由/统计逐项对应
    *,
    job: dict[str, Any],
    source_path: Path,
    vision: VisionPageClient,
    progress: ProgressCallback | None = None,
    preflight: PreflightCallback | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """源文件→页记录/块/模型;所有页成功才返回,否则抛 ImportProcessingError。

    preflight 在解析页数后、任何视觉调用前执行(租户日页预算 fail-closed)。
    """
    settings = get_settings()
    ext = _extension(str(job["doc_name"]))
    if ext == ".pdf":
        texts = await asyncio.to_thread(_pdf_texts, source_path)
        page_count = len(texts)
        if page_count > settings.doc_import_max_pages:
            raise ImportProcessingError("PAGE_LIMIT", "页数超过导入上限")
        if preflight is not None:
            await preflight(page_count)
        needs_vision = any(
            route_page(
                t,
                profile=str(job["parser_profile"]),
                min_chars=settings.doc_import_min_chars,
                empty_text_route="vision",
            ).route
            == "vision"
            for t in texts
        )
        with tempfile.TemporaryDirectory(prefix="km-import-") as tmp:
            images = (
                await asyncio.to_thread(_render_pdf, source_path, Path(tmp), page_count=page_count)
                if needs_vision
                else []
            )
            pages, model = await _page_records(
                job=job,
                texts=texts,
                images=images,
                vision=vision,
                min_chars=settings.doc_import_min_chars,
                empty_text_route="vision",
                progress=progress,
            )
    else:
        if preflight is not None:
            await preflight(1)
        # 文本/DOCX 没有页图可走 vision;解析结果按单文本页入库
        text = await _text_source(source_path, str(job["doc_name"]))
        pages, model = await _page_records(
            job=job,
            texts=[text],
            images=[],
            vision=vision,
            min_chars=0,
            progress=progress,
        )
    if not pages:
        raise ImportProcessingError("EMPTY_DOCUMENT", "文档没有可入库页面")
    chunks = build_page_chunks(
        str(job["doc_name"]), pages, sentence_boundary=settings.doc_chunk_sentence_boundary
    )
    if not chunks:
        raise ImportProcessingError("EMPTY_DOCUMENT", "文档没有可入库块")
    return pages, chunks, model


async def _page_records(  # pylint: disable=too-many-locals  # 页/块/模型逐项对应
    *,
    job: dict[str, Any],
    texts: list[str],
    images: list[Path],
    vision: VisionPageClient,
    min_chars: int,
    empty_text_route: Literal["blank", "vision"] = "blank",
    progress: ProgressCallback | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """逐页路由/抽取;文本页零出站,视觉页调用 agent。"""
    pages: list[dict[str, Any]] = []
    model = ""
    for idx, text in enumerate(texts, start=1):
        route = route_page(
            text,
            profile=str(job["parser_profile"]),
            min_chars=min_chars,
            empty_text_route=empty_text_route,
        )
        if route.route == "blank":
            continue
        if route.route == "text":
            blocks = _text_blocks(text)
            parser = "text"
            confidence: float | None = None
            source_sha = hashlib.sha256(text.encode()).hexdigest()
        else:
            if idx - 1 >= len(images):
                raise ImportProcessingError("PDF_RENDER_FAILED", "视觉页缺少渲染图")
            data = await asyncio.to_thread(images[idx - 1].read_bytes)
            body = await vision.extract(page_no=idx, mime="image/png", data=data)
            blocks = body["blocks"]
            parser = "vision"
            raw_conf = body.get("confidence")
            confidence = float(raw_conf) if isinstance(raw_conf, (int, float)) else None
            source_sha = hashlib.sha256(data).hexdigest()
            model = str(body.get("model") or model)
        pages.append(
            {
                "page_no": idx,
                "parser": parser,
                "blocks": blocks,
                "confidence": confidence,
                "source_sha": source_sha,
            }
        )
        if progress is not None and not await progress(len(texts), len(pages)):
            raise ImportCancelled
    return pages, model


async def _embed_children(
    chunks: list[dict[str, object]], *, doc_name: str
) -> list[list[float] | None]:
    """子块按 index_text 批量 embedding;失败显式失败(导入不做半向量)。"""
    child_texts = [index_text(doc_name, str(c["content"])) for c in chunks if c["level"] == "CHILD"]
    vectors: list[list[float] | None] = []
    embedder = get_agent_rag_client(get_redis())
    try:
        for start in range(0, len(child_texts), _EMBED_BATCH):
            vectors.extend(await embedder.embed(child_texts[start : start + _EMBED_BATCH]))
    except Exception as e:
        raise ImportProcessingError("EMBEDDING_FAILED", "embedding 失败") from e
    if len(vectors) != len(child_texts) or any(not v for v in vectors):
        raise ImportProcessingError("EMBEDDING_FAILED", "embedding 结果不完整")
    return vectors


def _source_or_fail(storage: DocumentImportStorage, rel_path: str) -> Path:
    """源文件必须存在;失败在 helper 内抛,避免 try 块内直接 raise 噪音。"""
    source_path = storage.source_path(rel_path)
    if not source_path.is_file():
        raise ImportProcessingError("SOURCE_MISSING", "源文件不存在")
    return source_path


def _check_page_budget(used: int, adding: int, limit: int) -> None:
    """租户日页预算检查;超限由 helper 抛 fail-closed 错误。"""
    if used + adding > limit:
        raise ImportProcessingError("PAGE_BUDGET", "租户当日导入页数预算已用尽")


async def _on_page_progress(repo: DocumentImportRepo, job_id: str, total: int, done: int) -> bool:
    """进度回调:取消/删除后返回 False,触发 worker 中止。"""
    if not await repo.update_progress(job_id=job_id, pages_total=total, pages_done=done):
        return False
    status = await repo.status(job_id)
    # 读事务到此结束:后续视觉抽取/向量化是长出站,不能整段占住池连接
    await repo.rollback()
    return status != CANCELLED


async def _preflight_budget(
    repo: DocumentImportRepo, tenant_id: str, job_id: str, limit: int, page_count: int
) -> None:
    """解析得到页数后原子预占租户日页预算;超限在任何视觉调用前失败。"""
    if not await repo.reserve_pages(
        tenant_id=tenant_id, job_id=job_id, page_count=page_count, limit=limit
    ):
        raise ImportProcessingError("PAGE_BUDGET", "租户当日导入页数预算已用尽")


async def _is_running(repo: DocumentImportRepo, job_id: str) -> bool:
    """作业是否仍在 RUNNING;读后结束事务,后续长出站不占池连接。"""
    status = await repo.status(job_id)
    await repo.rollback()
    return status == "RUNNING"


async def _find_imported_document(
    session: AsyncSession, *, ts_config: str, job: dict[str, Any]
) -> dict[str, Any] | None:
    """同名文档已是本次内容/解析档/版本时返回该行(幂等跳过),否则 None。

    只认异步导入写出的文档:同步上传的 content_hash 取解析后文本且不写
    parser_version,两种入库方式的 hash 口径不同,跨方式比较必然不相等。这里用
    parser_version 对齐把「不跨方式比较」写成显式条件,避免日后统一 hash
    口径时误把同步文档当同内容而跳过处理(那样会丢掉页级数据)。
    """
    existing = await SqlDocumentRepo(session, ts_config=ts_config).find_by_name(
        tenant_id=str(job["tenant_id"]),
        datasource_key=str(job["datasource_key"]),
        doc_name=str(job["doc_name"]),
    )
    if existing is None:
        return None
    if (
        str(existing["content_hash"]) != str(job["content_hash"])
        or existing.get("parse_profile") != str(job["parser_profile"])
        or existing.get("parser_version") != PAGE_PARSER_VERSION
    ):
        return None
    return existing


def _page_rows(pages: list[dict[str, Any]], job_id: str) -> list[dict[str, object]]:
    """页记录→document_pages 行(成功后同事务落库)。"""
    return [
        {
            **p,
            "job_id": job_id,
            "status": "SUCCEEDED",
            "layout_json": {"blocks": p["blocks"]},
        }
        for p in pages
    ]


async def _ensure_entity_job(
    session: AsyncSession,
    *,
    ts_config: str,
    tenant_id: str,
    datasource_key: str,
    document_id: str,
) -> None:
    """抽取端点已配置时补登记缺失的作业行(失败不阻断导入)。

    用于幂等跳过的重复导入:已有实体行的文档不会被重排,只补从未抽过的文档。"""
    from kongming.rag.entity_extract import build_doc_entity_extractor

    if build_doc_entity_extractor() is None:
        return
    try:
        await SqlDocumentRepo(session, ts_config=ts_config).ensure_entity_job(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_id=document_id,
        )
    except Exception:
        log.warning("实体抽取作业补登记失败(导入不阻断)", exc_info=True)


async def _finalize_import(  # pylint: disable=too-many-arguments
    session: AsyncSession,
    repo: DocumentImportRepo,
    *,
    job: dict[str, Any],
    job_id: str,
    pages: list[dict[str, Any]],
    chunks: list[dict[str, object]],
    vectors: list[list[float] | None],
    model: str,
    ts_config: str,
) -> str:
    """文档替换+元数据+作业终态同一事务;取消时整体回滚;返回文档 id。"""
    document_id = await apply_import_result(
        SqlDocumentRepo(session, ts_config=ts_config),
        job=job,
        chunks=chunks,
        vectors=vectors,
        pages=_page_rows(pages, job_id),
        parse_profile=str(job["parser_profile"]),
        parser_version=PAGE_PARSER_VERSION,
        commit=False,
    )
    await repo.set_vision_metadata(
        job_id=job_id,
        provider="agent",
        model=model or "text",
        parser_version=PAGE_PARSER_VERSION,
        commit=False,
    )
    # 实体抽取转后台:作业与文档同事务登记,导入成功即返回
    from kongming.rag.entity_extract import build_doc_entity_extractor

    if build_doc_entity_extractor() is not None:
        try:
            await SqlDocumentRepo(session, ts_config=ts_config).enqueue_entity_job(
                tenant_id=str(job["tenant_id"]),
                datasource_key=str(job["datasource_key"]),
                document_id=document_id,
            )
        except Exception:
            log.warning("实体抽取作业登记失败(导入不阻断)", exc_info=True)
    if await repo.mark_succeeded(job_id=job_id, document_id=document_id, commit=False):
        await session.commit()
        return document_id
    await session.rollback()
    return ""


async def _process_claimed(  # pylint: disable=too-many-locals  # 作业终态编排
    session: AsyncSession,
    repo: DocumentImportRepo,
    job: dict[str, Any],
) -> None:
    """处理已领取作业:逐页→embedding→原子替换→终态;失败 rollback 后落错误码。"""
    job_id = str(job["id"])
    _live_job_ids.add(job_id)
    try:
        await _process_claimed_body(session, repo, job)
    finally:
        _live_job_ids.discard(job_id)


async def _process_claimed_body(  # pylint: disable=too-many-locals  # 作业终态编排
    session: AsyncSession,
    repo: DocumentImportRepo,
    job: dict[str, Any],
) -> None:
    """已领取作业的处理主体(登记/注销活跃集合由 _process_claimed 收口)。"""
    job_id = str(job["id"])
    settings = get_settings()
    storage = DocumentImportStorage(Path(settings.doc_import_storage_dir))
    tenant_id = str(job["tenant_id"])

    try:
        source_path = _source_or_fail(storage, str(job["source_path"]))
        vision = VisionPageClient()
        try:
            pages, chunks, model = await process_pages(
                job=job,
                source_path=source_path,
                vision=vision,
                progress=partial(_on_page_progress, repo, job_id),
                preflight=partial(
                    _preflight_budget,
                    repo,
                    tenant_id,
                    job_id,
                    settings.doc_import_daily_pages,
                ),
            )
        finally:
            await vision.aclose()
        existing = await _find_imported_document(
            session, ts_config=settings.rag_fulltext_ts_config, job=job
        )
        if existing is not None:
            await repo.set_vision_metadata(
                job_id=job_id,
                provider="agent",
                model=model or "text",
                parser_version=PAGE_PARSER_VERSION,
            )
            # 幂等跳过同样要补登记抽取作业:抽取端点晚于首次导入开启时,该文档
            # 否则永远没有作业行(只补缺失行,已有状态不重排)
            await _ensure_entity_job(
                session,
                ts_config=settings.rag_fulltext_ts_config,
                tenant_id=tenant_id,
                datasource_key=str(job["datasource_key"]),
                document_id=str(existing["id"]),
            )
            await repo.mark_succeeded(job_id=job_id, document_id=str(existing["id"]))
            return
        used_pages = await repo.pages_used_today(tenant_id=tenant_id)
        _check_page_budget(used_pages, 0, settings.doc_import_daily_pages)
        if not await _is_running(repo, job_id):
            await session.rollback()
            return
        vectors = await _embed_children(chunks, doc_name=str(job["doc_name"]))
        if not await _is_running(repo, job_id):
            await session.rollback()
            return
        document_id = await _finalize_import(
            session,
            repo,
            job=job,
            job_id=job_id,
            pages=pages,
            chunks=chunks,
            vectors=vectors,
            model=model,
            ts_config=settings.rag_fulltext_ts_config,
        )
        if document_id:
            from kongming.rag.documents_service import build_document_profile_from_repo

            await build_document_profile_from_repo(
                SqlDocumentRepo(session, ts_config=settings.rag_fulltext_ts_config),
                get_agent_rag_client(get_redis()),
                tenant_id=tenant_id,
                datasource_key=str(job["datasource_key"]),
                doc_id=document_id,
                doc_name=str(job["doc_name"]),
            )
    except ImportCancelled:
        await session.rollback()
    except ImportProcessingError as e:
        await session.rollback()
        await repo.mark_failed(job_id=job_id, error_code=e.code, error_message=e.message)
    except IntegrityError:
        # 同名文档并发冲突(与同步上传 409 同语义):给可识别错误码,便于管理台提示重试
        await session.rollback()
        await repo.mark_failed(
            job_id=job_id, error_code="DOC_NAME_CONFLICT", error_message="同名文档并发冲突,请重试"
        )
    except Exception:
        await session.rollback()
        log.exception("文档导入作业失败 job=%s", job_id)
        await repo.mark_failed(
            job_id=job_id, error_code="INTERNAL_ERROR", error_message="导入处理失败"
        )


async def process_import_job(job_id: str) -> None:
    """按指定 job_id 领取并处理(测试/显式恢复入口;worker 走 process_next_import)。"""
    async with get_sessionmaker()() as session:
        repo = DocumentImportRepo(session)
        job = await repo.claim_job(job_id)
        if job is None:
            return
        await _process_claimed(session, repo, job)


async def process_next_import() -> bool:
    """worker 领取最早 QUEUED 作业并处理;无作业返回 False。"""
    async with get_sessionmaker()() as session:
        repo = DocumentImportRepo(session)
        job = await repo.claim_next()
        if job is None:
            return False
        await _process_claimed(session, repo, job)
        return True

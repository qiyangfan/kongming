"""rag 域用例异常→HTTP 的全局映射(HTTP 装配层;领域模块禁框架依赖)。"""

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.rag import models as m
from kongming.rag.document_imports import ImportConflict
from kongming.rag.ports import DocNotFound, DocumentConflict


def register_rag_error_handlers(app: "FastAPI") -> None:
    """rag 域全局映射入口:核心族与文档/导入族分两段注册。"""
    _register_core_handlers(app)
    _register_document_handlers(app)


def _register_document_handlers(app: "FastAPI") -> None:
    """文档域与导入域的异常映射(RagError 族之外的三类)。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(DocNotFound)
    async def _on_doc_not_found(_: Request, _e: DocNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "NOT_FOUND"})

    @app.exception_handler(DocumentConflict)
    async def _on_doc_conflict(_: Request, _e: DocumentConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "同名文档并发上传冲突,请重试"})

    @app.exception_handler(ImportConflict)
    async def _on_import_conflict(_: Request, _e: ImportConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "同一文档已有导入作业"})


_FIXED_STATUS: tuple[tuple[type[Exception], int, str], ...] = (
    # (异常, 状态码, detail);口径与既有端点逐字一致(防探测同形族不区分)
    (m.KnowledgeNotFound, 404, "NOT_FOUND"),
    (m.TeamWriteForbidden, 403, "TEAM_WRITE_FORBIDDEN"),
    (m.DatasourceInvalid, 400, "DATASOURCE_INVALID"),
    (m.SchemaNotAllowed, 400, "SCHEMA_NOT_ALLOWED"),
)

# 解析/切块类:400 带 str(e) 文案(schema 值不合法/文件类型/空文档/表名超长/超块数/文档超限)
_STR_400: tuple[type[Exception], ...] = (
    m.InvalidSchemaName,
    m.UnsupportedFileType,
    m.EmptyDocument,
    m.TableNameTooLong,
    m.TooManyBlocks,
    m.DocumentTooLarge,
)


def _register_core_handlers(app: "FastAPI") -> None:
    """rag 核心族→HTTP 的全局映射(数据驱动注册表;扩面只加表行)。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    def _fixed(status: int, detail: str) -> Callable[[Request, Exception], Awaitable[JSONResponse]]:
        async def handler(_: Request, _e: Exception) -> JSONResponse:
            return JSONResponse(status_code=status, content={"detail": detail})

        return handler

    def _str_400() -> Callable[[Request, Exception], Awaitable[JSONResponse]]:
        async def handler(_: Request, e: Exception) -> JSONResponse:
            return JSONResponse(status_code=400, content={"detail": str(e)})

        return handler

    for exc, status, detail in _FIXED_STATUS:
        app.add_exception_handler(exc, _fixed(status, detail))
    for exc in _STR_400:
        app.add_exception_handler(exc, _str_400())

"""rag 域用例异常→HTTP 的全局映射(HTTP 装配层;领域模块禁框架依赖)。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.rag import models as m


def register_rag_error_handlers(app: "FastAPI") -> None:  # noqa: C901  # 映射器骨架即分支表
    """rag 域 RagError 族→HTTP 的全局映射(端点不再各写 try/except 样板)。

    口径与既有端点逐字一致:KnowledgeNotFound→404 NOT_FOUND;
    TeamWriteForbidden→403 TEAM_WRITE_FORBIDDEN;
    DatasourceInvalid→400 DATASOURCE_INVALID;SchemaNotAllowed→400
    SCHEMA_NOT_ALLOWED;解析/切块类(InvalidSchemaName/UnsupportedFileType/
    EmptyDocument/TableNameTooLong/TooManyBlocks/DocumentTooLarge)→400 str(e)。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(m.KnowledgeNotFound)
    async def _on_not_found(_: Request, _e: m.KnowledgeNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "NOT_FOUND"})

    @app.exception_handler(m.TeamWriteForbidden)
    async def _on_team_forbidden(_: Request, _e: m.TeamWriteForbidden) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": "TEAM_WRITE_FORBIDDEN"})

    @app.exception_handler(m.DatasourceInvalid)
    async def _on_datasource(_: Request, _e: m.DatasourceInvalid) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": "DATASOURCE_INVALID"})

    @app.exception_handler(m.SchemaNotAllowed)
    async def _on_schema(_: Request, _e: m.SchemaNotAllowed) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": "SCHEMA_NOT_ALLOWED"})

    @app.exception_handler(m.InvalidSchemaName)
    async def _on_schema_name(_: Request, e: m.InvalidSchemaName) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(m.UnsupportedFileType)
    async def _on_file_type(_: Request, e: m.UnsupportedFileType) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(m.EmptyDocument)
    async def _on_empty(_: Request, e: m.EmptyDocument) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(m.TableNameTooLong)
    async def _on_name_long(_: Request, e: m.TableNameTooLong) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(m.TooManyBlocks)
    async def _on_too_many(_: Request, e: m.TooManyBlocks) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(m.DocumentTooLarge)
    async def _on_too_large(_: Request, e: m.DocumentTooLarge) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

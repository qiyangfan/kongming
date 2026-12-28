"""mcp 域用例异常→HTTP 的全局映射(HTTP 装配层;领域模块禁框架依赖)。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.mcp.models import McpServerExists, McpServerNotFound
from kongming.mcp.service import McpValidationError


def register_mcp_error_handlers(app: "FastAPI") -> None:
    """mcp 域用例异常→HTTP 的全局映射(端点不再各写 try/except 样板)。

    口径与既有端点逐字一致:McpValidationError→400 文案;
    McpServerNotFound→404 NOT_FOUND;McpServerExists→409 MCP_SERVER_EXISTS。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(McpValidationError)
    async def _on_validation_error(_: Request, e: McpValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(McpServerNotFound)
    async def _on_server_not_found(_: Request, _e: McpServerNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "NOT_FOUND"})

    @app.exception_handler(McpServerExists)
    async def _on_server_exists(_: Request, _e: McpServerExists) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "MCP_SERVER_EXISTS"})

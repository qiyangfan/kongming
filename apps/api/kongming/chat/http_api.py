"""chat 域用例异常→HTTP 的全局映射(HTTP 装配层;领域模块禁框架依赖)。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.chat.domain_errors import (
    InvalidDatasource,
    MessageNotFound,
    SessionNotFound,
    TenantForbidden,
)


def register_chat_error_handlers(app: "FastAPI") -> None:
    """chat 域用例异常→HTTP 的全局映射(端点不再各写 try/except 样板)。

    口径与既有端点逐字一致:TenantForbidden→403 TENANT_FORBIDDEN;
    SessionNotFound→404 SESSION_NOT_FOUND(不存在/越权/跨租户同形,防探测);
    MessageNotFound→404 MESSAGE_NOT_FOUND(同形不区分);
    InvalidDatasource→400 DATASOURCE_INVALID(不存在/禁用/越属同形,防 key 探测)。
    带 429/503 语义或响应头的配额族异常留在端点内翻译(需逐请求构造响应头)。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(TenantForbidden)
    async def _on_tenant_forbidden(_: Request, _e: TenantForbidden) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": "TENANT_FORBIDDEN"})

    @app.exception_handler(SessionNotFound)
    async def _on_session_not_found(_: Request, _e: SessionNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "SESSION_NOT_FOUND"})

    @app.exception_handler(MessageNotFound)
    async def _on_message_not_found(_: Request, _e: MessageNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "MESSAGE_NOT_FOUND"})

    @app.exception_handler(InvalidDatasource)
    async def _on_datasource_invalid(_: Request, _e: InvalidDatasource) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": "DATASOURCE_INVALID"})

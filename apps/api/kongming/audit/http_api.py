"""audit 域用例异常→HTTP 的全局映射(HTTP 装配层;领域模块禁框架依赖)。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.audit.service import AuditNotFound


def register_audit_error_handlers(app: "FastAPI") -> None:
    """audit 域用例异常→HTTP 的全局映射(端点不再各写 try/except 样板)。

    口径与既有端点逐字一致:AuditNotFound→403 AUDIT_FORBIDDEN(不存在与
    越权同形防探测)。按数据源/引擎可用性的 503 族属逐请求运营翻译,留在端点。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(AuditNotFound)
    async def _on_audit_not_found(_: Request, _e: AuditNotFound) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": "AUDIT_FORBIDDEN"})

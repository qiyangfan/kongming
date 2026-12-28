"""store 域用例异常到 HTTP 响应的统一映射。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.store.service import (
    GuardrailRejected,
    StoreForbidden,
    StoreNotFound,
    StoreValidationError,
)


def register_store_error_handlers(app: "FastAPI") -> None:
    """统一处理商店治理、越权和资源缺失错误。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(StoreForbidden)
    async def _on_forbidden(_: Request, e: StoreForbidden) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(e)})

    @app.exception_handler(StoreNotFound)
    async def _on_not_found(_: Request, _e: StoreNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "NOT_FOUND"})

    @app.exception_handler(StoreValidationError)
    async def _on_validation(_: Request, e: StoreValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(GuardrailRejected)
    async def _on_guardrail_rejected(_: Request, e: GuardrailRejected) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

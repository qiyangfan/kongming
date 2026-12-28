"""connector 域用例异常到 HTTP 响应的统一映射。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.connector.models import ConnectorExists, ConnectorNotFound, ConnectorValidationError


def register_connector_error_handlers(app: "FastAPI") -> None:
    """统一处理连接器校验、租户隔离和唯一键冲突。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(ConnectorExists)
    async def _on_exists(_: Request, _e: ConnectorExists) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "CONNECTOR_KEY_EXISTS"})

    @app.exception_handler(ConnectorValidationError)
    async def _on_validation(_: Request, e: ConnectorValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(ConnectorNotFound)
    async def _on_not_found(_: Request, _e: ConnectorNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "NOT_FOUND"})

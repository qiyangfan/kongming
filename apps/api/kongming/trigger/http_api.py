"""trigger 域用例异常到 HTTP 响应的统一映射。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.trigger.errors import (
    TargetNotFound,
    TriggerKeyTaken,
    TriggerNotFound,
    TriggerValidationError,
)
from kongming.trigger.models import CronError


def register_trigger_error_handlers(app: "FastAPI") -> None:
    """统一处理触发器规则、目标、冲突和缺失错误。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(CronError)
    async def _on_cron_error(_: Request, e: CronError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(TriggerValidationError)
    async def _on_validation(_: Request, e: TriggerValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(TargetNotFound)
    async def _on_target_not_found(_: Request, _e: TargetNotFound) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": "TARGET_NOT_FOUND"})

    @app.exception_handler(TriggerKeyTaken)
    async def _on_key_taken(_: Request, _e: TriggerKeyTaken) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "TRIGGER_KEY_TAKEN"})

    @app.exception_handler(TriggerNotFound)
    async def _on_not_found(_: Request, _e: TriggerNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "NOT_FOUND"})

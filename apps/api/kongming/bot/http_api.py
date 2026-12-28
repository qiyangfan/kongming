"""bot 域用例异常→HTTP 的全局映射(HTTP 装配层;领域模块禁框架依赖)。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.bot.models import InvalidBotKey, ToolSubsetViolation
from kongming.bot.service import ApiKeyInvalid, BotNotFound, GuardrailRejected


def register_bot_error_handlers(app: "FastAPI") -> None:
    """bot 域用例异常→HTTP 的全局映射(端点不再各写 try/except 样板)。

    口径:校验族 400 带「CODE: 文案」(文案含服务层具体原因,前端按码前缀
    识别);BotNotFound→404 BOT_NOT_FOUND(不存在/非本人/未公开同形,
    公开嵌入与 OpenAI 兼容端点统一此码)。带 429/503 语义或响应头的
    限流/配额族留在端点内翻译(需逐请求构造响应头)。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(InvalidBotKey)
    async def _on_invalid_bot_key(_: Request, e: InvalidBotKey) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": f"INVALID_BOT_KEY: {e}"})

    @app.exception_handler(ToolSubsetViolation)
    async def _on_tool_subset_violation(_: Request, e: ToolSubsetViolation) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": f"TOOL_SUBSET_VIOLATION: {e}"})

    @app.exception_handler(GuardrailRejected)
    async def _on_guardrail_rejected(_: Request, _e: GuardrailRejected) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": "GUARDRAIL_REJECTED"})

    @app.exception_handler(BotNotFound)
    async def _on_bot_not_found(_: Request, _e: BotNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "BOT_NOT_FOUND"})

    @app.exception_handler(ApiKeyInvalid)
    async def _on_api_key_invalid(_: Request, _e: ApiKeyInvalid) -> JSONResponse:
        return JSONResponse(status_code=401, content={"detail": "API_KEY_INVALID"})

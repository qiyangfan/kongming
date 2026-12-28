"""team 域用例异常→HTTP 的全局映射(HTTP 装配层;领域模块禁框架依赖)。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.team.models import (
    TeamForbiddenError,
    TeamNotFound,
    TeamStateConflict,
    TeamValidationError,
)


def register_team_error_handlers(app: "FastAPI") -> None:
    """team 域用例异常→HTTP 的全局映射(端点不再各写 try/except 样板)。

    口径与既有端点逐字一致:TeamValidationError→400 文案;TeamNotFound→404
    NOT_FOUND(不存在/跨租户/非成员同形);TeamForbiddenError→403 文案
    (权限不足);TeamStateConflict→409 文案(末位 OWNER 保护等状态冲突)。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(TeamValidationError)
    async def _on_validation_error(_: Request, e: TeamValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(TeamNotFound)
    async def _on_not_found(_: Request, _e: TeamNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "NOT_FOUND"})

    @app.exception_handler(TeamForbiddenError)
    async def _on_forbidden(_: Request, e: TeamForbiddenError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(e)})

    @app.exception_handler(TeamStateConflict)
    async def _on_state_conflict(_: Request, e: TeamStateConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(e)})

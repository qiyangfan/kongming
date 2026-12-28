"""workflow 域用例异常→HTTP 的全局映射(HTTP 装配层;领域模块禁框架依赖)。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.workflow.service import (
    WorkflowConflict,
    WorkflowDisabled,
    WorkflowForbidden,
    WorkflowNotFound,
    WorkflowValidationError,
)


def register_workflow_error_handlers(app: "FastAPI") -> None:
    """workflow 域用例异常→HTTP 的全局映射(端点不再各写 try/except 样板)。

    口径与既有端点逐字一致:WorkflowValidationError→400 文案;
    WorkflowNotFound→404 NOT_FOUND;WorkflowForbidden→403 TEAM_ROLE_FORBIDDEN;
    WorkflowConflict→409 WORKFLOW_CONFLICT(并发版本冲突);
    WorkflowDisabled→409 WORKFLOW_DISABLED。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(WorkflowValidationError)
    async def _on_validation_error(_: Request, e: WorkflowValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

    @app.exception_handler(WorkflowNotFound)
    async def _on_not_found(_: Request, _e: WorkflowNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "NOT_FOUND"})

    @app.exception_handler(WorkflowForbidden)
    async def _on_forbidden(_: Request, _e: WorkflowForbidden) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": "TEAM_ROLE_FORBIDDEN"})

    @app.exception_handler(WorkflowConflict)
    async def _on_conflict(_: Request, _e: WorkflowConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "WORKFLOW_CONFLICT"})

    @app.exception_handler(WorkflowDisabled)
    async def _on_disabled(_: Request, _e: WorkflowDisabled) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "WORKFLOW_DISABLED"})

"""task 域用例异常→HTTP 的全局映射(HTTP 装配层;领域模块禁框架依赖)。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.task import errors as me


def register_task_error_handlers(app: "FastAPI") -> None:
    """task 域用例异常→HTTP 的全局映射(端点不再各写 try/except 样板)。

    口径与既有端点逐字一致:TaskNotFound→404 NOT_FOUND;
    TaskConflict(含 TaskInvalidTransition)→409;TopologyBotNotFound→422 INVALID_BOT。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(me.TaskNotFound)
    async def _on_not_found(_: Request, _e: me.TaskNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "NOT_FOUND"})

    @app.exception_handler(me.TaskConflict)
    async def _on_conflict(_: Request, e: me.TaskConflict) -> JSONResponse:
        # 非法迁移的审计事件由用例层在抛出前自行提交(service 的拒绝路径先 commit 再 raise;
        # FastAPI 在异常处理器运行前已走依赖 teardown,此处 commit 无效)
        return JSONResponse(status_code=409, content={"detail": str(e)})

    @app.exception_handler(me.TopologyBotNotFound)
    async def _on_bad_bot(_: Request, e: me.TopologyBotNotFound) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": f"INVALID_BOT: {e}"})

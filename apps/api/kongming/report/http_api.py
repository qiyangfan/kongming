"""report 域用例异常→HTTP 的全局映射(HTTP 装配层;领域模块禁框架依赖)。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

from kongming.report import service as svc


def register_report_error_handlers(app: "FastAPI") -> None:
    """report 域用例异常→HTTP 的全局映射(端点不再各写 try/except 样板)。

    口径与既有端点逐字一致:ReportNotFound→404 NOT_FOUND;ReportConflict→409;
    InvalidSectionPayload(编辑载荷校验)→422。"""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    @app.exception_handler(svc.ReportNotFound)
    async def _on_not_found(_: Request, _e: svc.ReportNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "NOT_FOUND"})

    @app.exception_handler(svc.ReportConflict)
    async def _on_conflict(_: Request, e: svc.ReportConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(e)})

    @app.exception_handler(svc.InvalidSectionPayload)
    async def _on_invalid_section_payload(_: Request, e: svc.InvalidSectionPayload) -> JSONResponse:
        # save_edit 载荷校验(章节不存在/字段越界/空编辑)沿用旧端点口径:422 str(e);
        # 不再挂裸 ValueError——服务端内部错误不再被吞成 422
        return JSONResponse(status_code=422, content={"detail": str(e)})

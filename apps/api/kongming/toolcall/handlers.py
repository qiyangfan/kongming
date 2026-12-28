"""内建工具 handler 与分派表(执行协议的变化轴,独立于防御编排演化)。

本模块承载 L4 参数校验与按工具名/前缀族的 handler 分派;防御层
(租户/权限/限流/配额)留在 service.py。handler 以 mixin 形式组合进
ToolCallService(self 显式注解),分派表在模块级单源。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import jsonschema
import sqlglot
from sqlglot.errors import SqlglotError

from kongming.sqlfw.guard import check as sql_check
from kongming.sqlfw.liannu_policy import READONLY_ROOTS as _READONLY_ROOTS
from kongming.toolcall.models import ToolDef, WebSearchError
from kongming.toolgateway.models import (
    CONNECTOR_TOOL_PREFIX,
    FAILURE_UNDELIVERED_PREFIX,
    WEBSEARCH_COUNT_DEFAULT,
)

if TYPE_CHECKING:
    from kongming.toolcall.service import ToolCallService, ToolPorts

# 注入载荷按 UTF-8 字节计数，1 MB 上限低于 runner 的 2 MB stdin 限制。
_DATA_INJECT_CAP = 1 * 1024 * 1024


class SandboxUnavailableError(Exception):
    """沙箱未启用(组合根未注入 runner 时的 handler 收敛;
    经分发兜底映射 ERROR+审计,不裸 500)。"""


# SQL 类工具的 sql 参数语义预检(L4 的一部分):JSON Schema 管结构,sqlglot
# 根节点判定管「必须是只读语句形态」——DROP 在到达防火墙前即被参数校验层
# 拒绝(spec scenario 字面语义)。首关键字白名单改为 AST 根判定——
# 注释形态(-- /* */ 前缀的合法 SELECT)不再误拒;语法畸形放行给下游
# (防火墙/执行路由给出整洁错误,LLM 自纠)。
# run_python_code 的 data_sql(可选参数)同规——映射表驱动,参数名按工具取。
# 根类型元组与 sqlfw 引擎单源(见 tests/test_reserved_single_source.py 恒等断言)。

_SQL_PARAM_BY_TOOL: dict[str, str] = {
    "validate_sql": "sql",
    "execute_sql": "sql",
    "run_python_code": "data_sql",
}


def _compute_delta(args: dict[str, object]) -> dict[str, object]:
    """增幅百分比 (target-base)/|base|*100;零副作用纯计算。

    入参白名单校验在 Agent 面(唯一持有本轮结果/stats 白名单);本 handler
    供工作流等控制面通道复用同一公式,不做跨请求白名单臆测。
    """
    base = args.get("base")
    target = args.get("target")
    if not isinstance(base, (int, float)) or isinstance(base, bool):
        return {"status": "error", "reason": "base 必须是数值"}
    if not isinstance(target, (int, float)) or isinstance(target, bool):
        return {"status": "error", "reason": "target 必须是数值"}
    if base == 0:
        return {"status": "error", "reason": "base=0,无法计算增幅"}
    pct = (float(target) - float(base)) / abs(float(base)) * 100.0
    return {
        "status": "executed",
        "delta_pct": round(pct, 4),
        "inputs": {"base": float(base), "target": float(target)},
    }


def _compute_share(args: dict[str, object]) -> dict[str, object]:
    """占比 part/total;与 _compute_delta 同哲学。"""
    part = args.get("part")
    total = args.get("total")
    if not isinstance(part, (int, float)) or isinstance(part, bool):
        return {"status": "error", "reason": "part 必须是数值"}
    if not isinstance(total, (int, float)) or isinstance(total, bool):
        return {"status": "error", "reason": "total 必须是数值"}
    if total == 0:
        return {"status": "error", "reason": "total=0,无法计算占比"}
    ratio = float(part) / float(total)
    return {
        "status": "executed",
        "share": round(ratio, 6),
        "share_pct": round(ratio * 100.0, 4),
        "inputs": {"part": float(part), "total": float(total)},
    }


def validate_args(tool: ToolDef, args: dict[str, object]) -> str | None:
    """L4 参数校验(纯函数):JSON Schema 结构校验 + SQL 工具语义预检。"""
    try:
        jsonschema.validate(args, tool.parameters)
    except jsonschema.ValidationError as e:
        return f"ARGS_INVALID: {e.message[:120]}"
    except Exception as e:  # noqa: BLE001
        # 敌意/畸形 schema(外部 MCP 快照面)会抛非 ValidationError
        # (SchemaError/_WrappedReferencingError 等)——收敛
        # ARGS_INVALID 结构化回灌,不裸 500;注册时 check_schema 降级是
        # 主闸,此处为纵深二层
        return f"ARGS_INVALID: schema 非法({type(e).__name__})"
    sql_param = _SQL_PARAM_BY_TOOL.get(tool.name)
    if sql_param is not None:
        sql = args.get(sql_param)
        if isinstance(sql, str) and sql.strip():
            try:
                stmts = [st for st in sqlglot.parse(sql, dialect="postgres") if st is not None]
            except (SqlglotError, RecursionError):
                # RecursionError 不属于 SqlglotError；也按语法错误交给防火墙处理，避免绕过审计。
                stmts = []
            if len(stmts) > 1:
                # 多语句=非单条 SELECT(schema 明文语义;下游防火墙本会拦,
                # 在参数校验层即拒)
                return f"ARGS_INVALID: {sql_param} 必须为单条语句"
            if stmts and not isinstance(stmts[0], _READONLY_ROOTS):
                return (
                    f"ARGS_INVALID: {sql_param} 必须为只读 SELECT 语句"
                    f"(根节点 {type(stmts[0]).__name__})"
                )
    return None


@dataclass(frozen=True)
class HandlerCtx:
    """handler 分派的请求上下文(与工具无关的调用参数平铺)。"""

    trace_id: str
    tenant_key: str
    tenant_id: str
    user_id: str
    datasource_key: str
    idem: str | None


_BuiltinHandler = Callable[
    ["ToolCallService", dict[str, object], HandlerCtx], Awaitable[dict[str, object]]
]
_FamilyHandler = Callable[
    ["ToolCallService", str, dict[str, object], HandlerCtx], Awaitable[dict[str, object]]
]


def _sync_handler(
    fn: Callable[[dict[str, object]], dict[str, object]],
) -> _BuiltinHandler:
    """纯函数 handler 适配为分派协程(计算在事件循环内同步完成,与原实现一致)。"""

    async def _handler(
        _svc: ToolCallService, args: dict[str, object], _ctx: HandlerCtx
    ) -> dict[str, object]:
        return fn(args)

    return _handler


class HandlerMixin:
    """内建工具 handler 集(组合进 ToolCallService;仅触端口,不做防御判定)。

    宿主面以 TYPE_CHECKING 声明承载类型检查,运行时零注入。"""

    if TYPE_CHECKING:
        _ports: ToolPorts

    async def validate_sql(self, args: dict[str, object], ctx: HandlerCtx) -> dict[str, object]:
        verdict = sql_check(str(args["sql"]))
        return {"passed": verdict.passed, "reason": verdict.reason}

    async def execute_sql(self, args: dict[str, object], ctx: HandlerCtx) -> dict[str, object]:
        return await self._ports.sql.run(
            trace_id=ctx.trace_id,
            tenant_key=ctx.tenant_key,
            # 工具参数可显式指定数据源(覆盖请求级缺省)
            datasource_key=str(args.get("datasource_key") or ctx.datasource_key),
            sql_text=str(args["sql"]),
            user_id=ctx.user_id,
            question=None,
        )

    async def rag_retrieve(self, args: dict[str, object], ctx: HandlerCtx) -> dict[str, object]:
        return await self._ports.rag.retrieve(
            tenant_key=ctx.tenant_key,
            datasource_key=ctx.datasource_key,
            question=str(args["question"]),
        )

    async def web_search(self, args: dict[str, object], ctx: HandlerCtx) -> dict[str, object]:
        """联网检索(经网关域执行器)。"""
        # 注册表已过注册条件(供应商+key 齐备)才可能到达此处;
        # 端口缺失=装配漂移,收敛 WebSearchError(分发兜底 ERROR,不裸崩)
        if self._ports.websearch is None:
            raise WebSearchError(f"{FAILURE_UNDELIVERED_PREFIX} 联网检索未接线(部署缺陷)")
        # 缺省 5 与注册表 schema description 标注一致;L4 已校验 ∈[1,10],
        # 此处按非布尔 int 收窄(L4 之外的纵深一层)
        count = args.get("count")
        default = WEBSEARCH_COUNT_DEFAULT
        cards = await self._ports.websearch.search(
            query=str(args["query"]),
            count=count if isinstance(count, int) and not isinstance(count, bool) else default,
        )
        # 观察整形:检索卡已过策略器 allowlist(评分/追踪参数不入上下文),
        # 空结果如实表达(count=0),由 LLM 决定改写问句或据实回答
        return {"count": len(cards), "results": cards}

    async def run_code(self, args: dict[str, object], ctx: HandlerCtx) -> dict[str, object]:
        return await self._run_python_code(
            args,
            trace_id=ctx.trace_id,
            tenant_key=ctx.tenant_key,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            datasource_key=ctx.datasource_key,
        )

    async def announce(self, args: dict[str, object], ctx: HandlerCtx) -> dict[str, object]:
        ann_id, created = await self._ports.repo.insert_announcement(
            tenant_id=ctx.tenant_id,
            title=str(args["title"]),
            content=str(args["content"]),
            publisher_id=ctx.user_id,
            idempotency_key=ctx.idem or "",
        )
        return {"announcement_id": ann_id, "created": created}

    async def mcp_family(
        self, name: str, args: dict[str, object], ctx: HandlerCtx
    ) -> dict[str, object]:
        """MCP 动态工具:出站执行(未接线=部署缺陷)。"""
        if self._ports.mcp is None:
            raise LookupError("MCP 出站执行未接线(部署缺陷)")
        return await self._ports.mcp.call(tenant_id=ctx.tenant_id, qualified=name, args=args)

    async def connector_family(
        self, name: str, args: dict[str, object], ctx: HandlerCtx
    ) -> dict[str, object]:
        """租户连接器经网关切面执行(出口校验→SSRF→出站→分类);
        端口缺失=装配漂移,收敛 ConnectorError(分发兜底 ERROR,不裸崩)。"""
        if self._ports.connector is None:
            from kongming.toolcall.models import ConnectorError

            raise ConnectorError(f"{FAILURE_UNDELIVERED_PREFIX} 连接器未接线(部署缺陷)")
        return await self._ports.connector.call(tenant_id=ctx.tenant_id, name=name, args=dict(args))

    async def _run_python_code(
        self,
        args: dict[str, object],
        *,
        trace_id: str,
        tenant_key: str,
        tenant_id: str,
        user_id: str,
        datasource_key: str,
    ) -> dict[str, object]:
        """沙箱执行 handler。data_sql 六层防御取数注入(行级/防火墙
        与 execute_sql 工具同构);1MB 注入闸防内存放大;未启用收敛
        SandboxUnavailableError(由分发兜底映射 ERROR)。"""
        if self._ports.sandbox is None:
            raise SandboxUnavailableError("沙箱未启用(SANDBOX_DISABLED)")
        data: dict[str, object] | None = None
        data_sql = args.get("data_sql")
        if isinstance(data_sql, str) and data_sql.strip():
            sql_result = await self._ports.sql.run(
                trace_id=trace_id,
                tenant_key=tenant_key,
                datasource_key=datasource_key,
                sql_text=data_sql,
                user_id=user_id,
                question=None,
            )
            if sql_result.get("verdict") != "PASS":
                # 取数未过检:沙箱不启动,原样返回(verdict/reason 供 LLM 自纠)
                return {
                    "status": "ERROR",
                    "error": f"data_sql 未过检: {sql_result.get('reason')}",
                    "verdict": sql_result.get("verdict"),
                }
            payload: dict[str, object] = {
                "columns": sql_result.get("columns") or [],
                "rows": sql_result.get("rows") or [],
            }
            if (
                len(json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"))
                > _DATA_INJECT_CAP
            ):
                return {
                    "status": "ERROR",
                    "error": f"数据注入超 {_DATA_INJECT_CAP // 1024 // 1024}MB 上限,"
                    "请收窄 data_sql(WHERE/LIMIT)",
                }
            data = payload
        return await self._ports.sandbox.execute(
            code=str(args["code"]),
            data=data,
            trace_id=trace_id,
            user_id=user_id,
            tenant_id=tenant_id,
        )


async def dispatch(
    svc: ToolCallService,
    tool: ToolDef,
    args: dict[str, object],
    ctx: HandlerCtx,
) -> dict[str, object]:
    """按工具名分派 handler:内置表 + 前缀族(动态派发参数随身携带)。"""
    handler = _BUILTIN_HANDLERS.get(tool.name)
    if handler is not None:
        return await handler(svc, args, ctx)
    for prefix, family in _FAMILY_HANDLERS:
        if tool.name.startswith(prefix):
            return await family(svc, tool.name, args, ctx)
    raise LookupError(f"无 handler 的工具: {tool.name}")  # 注册表与分发漂移防御


# 内置工具分派表(工具名 → handler);前缀族按声明顺序匹配,内置表未命中的
# 动态形态(mcp__/http__)在此分派。表引用 HandlerMixin 方法(运行时即
# ToolCallService 的未绑定方法,无循环 import)。
_BUILTIN_HANDLERS: dict[str, _BuiltinHandler] = {
    "validate_sql": HandlerMixin.validate_sql,
    "execute_sql": HandlerMixin.execute_sql,
    "rag_retrieve": HandlerMixin.rag_retrieve,
    "web_search": HandlerMixin.web_search,
    "run_python_code": HandlerMixin.run_code,
    "create_system_announcement": HandlerMixin.announce,
    # 纯计算 handler 同步返回,由 _sync_handler 包成协程签名统一分派
    "compute_delta": _sync_handler(_compute_delta),
    "compute_share": _sync_handler(_compute_share),
}

_FAMILY_HANDLERS: tuple[tuple[str, _FamilyHandler], ...] = (
    ("mcp__", HandlerMixin.mcp_family),
    (CONNECTOR_TOOL_PREFIX, HandlerMixin.connector_family),
)


def tool_domain(tool_name: str, connector_hit: bool | None) -> str | None:
    """域标签:连接器命中覆写为 http;静态域工具(含未注册)恒走映射表。"""
    from kongming.toolgateway.models import CONNECTOR_DOMAIN, DOMAIN_TOOLS

    return CONNECTOR_DOMAIN if connector_hit else DOMAIN_TOOLS.get(tool_name)

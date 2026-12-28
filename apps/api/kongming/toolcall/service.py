"""工具调用用例编排:六层防御管线(租户→解析→权限/意图/参数→限流→配额→分发)。

handler 分派在 handlers.py,写工具确认流在 confirm.py(各自的变化轴独立
演化);本文件持端口组、限额与执行审计收口。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from kongming.toolcall.confirm import ConfirmFlowMixin
from kongming.toolcall.confirm import ConfirmOutcome as ConfirmOutcome
from kongming.toolcall.handlers import (
    HandlerCtx,
    HandlerMixin,
    dispatch,
    tool_domain,
    validate_args,
)
from kongming.toolcall.models import (
    ToolAuditEntry,
    ToolDef,
    ToolOutcome,
    args_digest,
    derive_idempotency_key,
)
from kongming.toolcall.ports import (
    AuditWriter,
    ConfirmReplyStore,
    ConnectorToolGate,
    DynamicToolResolver,
    IntentReviewer,
    McpToolCaller,
    PermReader,
    RagRetriever,
    RateLimiter,
    SandboxExecutor,
    SqlExecutor,
    ToolRepo,
    WebSearchPort,
)
from kongming.toolcall.registry import effective, get_tool
from kongming.toolgateway.models import CONNECTOR_DOMAIN, CONNECTOR_TOOL_PREFIX

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ExecRequest:
    """工具执行请求(字段平铺;审计收口与各防御层共用)。"""

    trace_id: str
    tenant_key: str
    datasource_key: str
    user_id: str
    tool_name: str
    args: dict[str, object]
    idempotency_key: str | None
    channel: str


class _ExecFinisher:
    """执行审计收口:每次终态落一行审计并计量耗时;PENDING_CONFIRM 以审计行 id
    作确认号(写失败 fail-closed 转 ERROR,挂起态不可用,不假装已挂起)。"""

    def __init__(
        self,
        writer: AuditWriter,
        *,
        req: _ExecRequest,
        tenant_id: str,
        domain: str | None,
        started: float,
    ) -> None:
        self._writer = writer
        self._req = req
        self._tenant_id = tenant_id
        self._domain = domain
        self._started = started

    async def __call__(
        self,
        status: str,
        *,
        reason: str | None = None,
        result: dict[str, object] | None = None,
        confirm_id: str | None = None,
        idem: str | None = None,
        expires_at: datetime | None = None,
        args_json: dict[str, object] | None = None,
    ) -> ToolOutcome:
        req = self._req
        elapsed = int((time.monotonic() - self._started) * 1000)
        row_id = await self._writer.record(
            ToolAuditEntry(
                trace_id=req.trace_id,
                user_id=req.user_id,
                tenant_id=self._tenant_id,
                tool_name=req.tool_name,
                status=status,
                args_digest=args_digest(req.args),
                args_json=args_json,
                error_reason=reason,
                duration_ms=elapsed,
                datasource_key=req.datasource_key,
                channel=req.channel,
                idempotency_key=idem,
                expires_at=expires_at,
                # 域标签在解析期随工具落定(静态域=映射表;连接器=http)
                domain=self._domain,
            )
        )
        if status == "PENDING_CONFIRM":
            if row_id is None:
                return ToolOutcome(status="ERROR", reason="审计写入失败", duration_ms=elapsed)
            confirm_id = row_id
        from kongming.control.events import report_product_event

        report_product_event(
            "tool.call",
            tenant_id=self._tenant_id,
            user_id=req.user_id,
            attributes={
                "tool_name": req.tool_name,
                "status": status,
                "domain": self._domain or "",
                "channel": req.channel,
            },
        )
        return ToolOutcome(
            status=status,  # type: ignore[arg-type]  # 调用方仅传合法枚举
            reason=reason,
            result=result,
            confirm_id=confirm_id,
            duration_ms=elapsed,
        )


@dataclass(frozen=True)
class ToolPorts:
    """工具调用端口组:构造参数收敛,避免签名随能力扩张持续膨胀。"""

    repo: ToolRepo
    writer: AuditWriter
    perms: PermReader
    limiter: RateLimiter
    sql: SqlExecutor
    rag: RagRetriever
    reply: ConfirmReplyStore
    intent: IntentReviewer | None = None  # 工具意图审核(未注入=关闭)
    sandbox: SandboxExecutor | None = None  # 沙箱执行(未注入=未启用)
    resolver: DynamicToolResolver | None = None  # 动态工具(MCP,未注入=纯静态)
    mcp: McpToolCaller | None = None  # MCP 出站执行
    websearch: WebSearchPort | None = None  # 联网检索(未注入=工具未注册)
    connector: ConnectorToolGate | None = None  # HTTP 连接器(未注入=不可用)


@dataclass(frozen=True)
class ToolLimits:
    """速率/确认/域配额限制组(组合根按 Settings 装配)。"""

    rate_per_minute: int
    confirm_ttl_minutes: int
    websearch_quota: int | None = None  # websearch 域配额(独立分桶)
    connector_quota: int | None = None  # http 连接器域配额(独立分桶)


class ToolCallService(HandlerMixin, ConfirmFlowMixin):
    def __init__(self, ports: ToolPorts, *, limits: ToolLimits) -> None:
        """端口与限额分组注入;域配额按域分桶(单一配置值当全域值会让新域
        挤占既有域配额,http 桶同口径)。"""
        self._ports = ports
        self._limits = limits
        self._domain_quotas: dict[str, int | None] = {
            "websearch": limits.websearch_quota,
            CONNECTOR_DOMAIN: limits.connector_quota,
        }

    # ── 六层防御编排 ──

    async def execute_tool(
        self,
        *,
        trace_id: str,
        tenant_key: str,
        datasource_key: str,
        user_id: str,
        tool_name: str,
        args: dict[str, object],
        idempotency_key: str | None,
        channel: str = "chat",
    ) -> ToolOutcome:
        """请求字段平铺入口:收敛为请求对象后交给执行链。"""
        return await self._execute(
            _ExecRequest(
                trace_id=trace_id,
                tenant_key=tenant_key,
                datasource_key=datasource_key,
                user_id=user_id,
                tool_name=tool_name,
                args=args,
                idempotency_key=idempotency_key,
                channel=channel,
            )
        )

    async def _execute(self, req: _ExecRequest) -> ToolOutcome:
        """六层防御编排(租户→解析→权限/意图/参数→限流→配额→分发)。"""
        started = time.monotonic()
        # L1:租户解析 + 绑定复校(异常上抛,router 映射 404/403,不落审计——
        # 与 internal/sql/execute 同口径:无租户主体时不落)
        tenant_id = await self._ports.repo.resolve_tenant(req.tenant_key)
        await self._ports.repo.assert_bound(user_id=req.user_id, tenant_id=tenant_id)
        tool, connector_hit = await self._resolve_tool(tenant_id=tenant_id, name=req.tool_name)
        # 域标签:静态域工具(含未注册)恒走映射(既有口径);连接器
        # 命中覆写为 http(审计域标签与配额桶共用)
        resolved_domain = tool_domain(req.tool_name, connector_hit)
        finish = _ExecFinisher(
            self._ports.writer,
            req=req,
            tenant_id=tenant_id,
            domain=resolved_domain,
            started=started,
        )
        denied = (
            "TOOL_NOT_REGISTERED"
            if tool is None
            else await self._precheck(tool, req=req, tenant_id=tenant_id)
        )
        if denied is not None:
            return await finish("REJECTED", reason=denied)
        tool = cast("ToolDef", tool)  # 未注册已在 denied 分流,余下必为工具定义
        # L5a:限流(固定窗口;权限拒绝先于限流判定——无权请求不消耗配额)
        if not await self._ports.limiter.allow(
            f"{tenant_id}:{req.user_id}", limit=self._limits.rate_per_minute, window_sec=60
        ):
            return await finish("RATE_LIMITED", reason="RATE_LIMITED")
        idem = self._write_idempotency(tool, req=req)
        if tool.write and tool.require_confirm:
            expires = datetime.now(UTC) + timedelta(minutes=self._limits.confirm_ttl_minutes)
            return await finish(
                "PENDING_CONFIRM",
                reason="需用户确认后执行",
                idem=idem,
                expires_at=expires,
                args_json=req.args,  # 原文留存:确认后重放
            )
        over_quota = await self._quota_exceeded(
            tenant_id=tenant_id, user_id=req.user_id, domain=resolved_domain
        )
        if over_quota:
            return await finish("RATE_LIMITED", reason="RATE_LIMITED: 域配额超限")
        # handler 分发(执行期异常收敛 ERROR,防御层兜底)
        try:
            result = await self._dispatch(
                tool,
                req.args,
                trace_id=req.trace_id,
                tenant_key=req.tenant_key,
                tenant_id=tenant_id,
                user_id=req.user_id,
                datasource_key=req.datasource_key,
                idem=idem,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("工具执行异常 tool=%s trace=%s: %s", req.tool_name, req.trace_id, e)
            return await finish("ERROR", reason=str(e)[:200])
        return await finish("EXECUTED", result=result, idem=idem)

    async def _precheck(self, tool: ToolDef, *, req: _ExecRequest, tenant_id: str) -> str | None:
        """L2 权限点 → 写工具意图审核 → L4 参数校验;返回拒绝原因或 None。"""
        if tool.perm_code not in await self._ports.perms.list_codes(req.user_id):
            return f"TOOL_PERMISSION_DENIED: {tool.perm_code}"
        # 先审核写工具意图，再校验参数；超阈值时拒绝并写入两条审计记录。
        if tool.write and self._ports.intent is not None:
            write_tools = [d.name for d in effective().values() if d.write]
            attempts = await self._ports.repo.count_write_calls(req.trace_id, write_tools)
            if not await self._ports.intent.allow(
                trace_id=req.trace_id,
                user_id=req.user_id,
                tenant_id=tenant_id,
                tool_write=True,
                write_attempts=attempts,
            ):
                return "GUARDRAIL_BLOCKED: 工具意图审核未通过"
        # L4:参数 JSON Schema + 语义预检
        return validate_args(tool, req.args)

    def _write_idempotency(self, tool: ToolDef, *, req: _ExecRequest) -> str | None:
        """L6 幂等键:仅写工具需要(调用方传入优先,否则按请求派生)。"""
        if not tool.write:
            return None
        return req.idempotency_key or derive_idempotency_key(
            user_id=req.user_id, tool_name=req.tool_name, args=req.args
        )

    async def _quota_exceeded(self, *, tenant_id: str, user_id: str, domain: str | None) -> bool:
        """域配额第二维度(网关域工具的固定窗口叠加;内置工具不受影响;
        按域分桶,各域配额互不挤占)。桶键=域标签:按 tool_name 分桶会让
        多工具域的实际吞吐放大 N 倍。"""
        quota = self._domain_quotas.get(domain or "")
        if not quota:
            return False
        return not await self._ports.limiter.allow(
            f"toolgw:{tenant_id}:{user_id}:{domain}", limit=quota, window_sec=60
        )

    async def _resolve_tool(self, *, tenant_id: str, name: str) -> tuple[ToolDef | None, bool]:
        """静态注册表优先;连接器域按前缀解析(租户行);未命中查动态
        解析(MCP 快照,未注入=纯静态)。
        返回 (工具定义, 是否连接器工具)——域标签不在解析期落定:静态域工具
        (含未注册形态)恒走 DOMAIN_TOOLS 映射(既有口径),仅连接器命中
        覆写为 http。"""
        tool = get_tool(name)
        if tool is not None:
            return tool, False
        if name.startswith(CONNECTOR_TOOL_PREFIX) and self._ports.connector is not None:
            resolved = await self._ports.connector.resolve(tenant_id=tenant_id, name=name)
            if resolved is not None:
                return resolved, True
        if self._ports.resolver is None:
            return None, False
        return await self._ports.resolver.resolve(tenant_id=tenant_id, name=name), False

    # ── handler 分发 ──

    async def _dispatch(
        self,
        tool: ToolDef,
        args: dict[str, object],
        *,
        trace_id: str,
        tenant_key: str,
        tenant_id: str,
        user_id: str,
        datasource_key: str,
        idem: str | None,
    ) -> dict[str, object]:
        """按工具名分派 handler(分派表与 handler 见 handlers.py)。"""
        return await dispatch(
            self,
            tool,
            args,
            HandlerCtx(
                trace_id=trace_id,
                tenant_key=tenant_key,
                tenant_id=tenant_id,
                user_id=user_id,
                datasource_key=datasource_key,
                idem=idem,
            ),
        )


# ── 管理面 ──
# 审计分页查询的行级可见性在 router 端点收口(非 ALL 强制本人,覆盖传值),
# 与 audit 域「service 收口」形态不同:本域查询面无独立 service 用例,
# 端点直调 repo(单行可见性判定无复用方,不过度抽象)。

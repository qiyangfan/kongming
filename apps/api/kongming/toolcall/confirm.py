"""写工具确认流(chat 会话通道 + 任务通道)与确认终态映射。

本模块承载确认状态机:幂等收口、过期/拒绝、复校→配额→分发共享骨架。
确认重放复用了 service 的防御件(_recheck 依赖 _resolve_tool/_quota_exceeded
与 handlers.validate_args);复校序变更只改 _recheck_quota_dispatch 一处。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from kongming.toolcall.handlers import tool_domain, validate_args
from kongming.toolcall.models import (
    ConfirmNotFound,
    TenantNotFound,
    ToolAuditEntry,
    ToolDef,
    ToolOutcome,
    ToolStatus,
    args_digest,
)
from kongming.toolgateway.models import CONNECTOR_DOMAIN

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from kongming.toolcall.service import ToolPorts

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConfirmOutcome:
    """确认端点结果(传输语义小写)。"""

    status: str  # executed / confirm_rejected / confirm_expired / rejected / error
    reason: str | None = None
    result: dict[str, object] | None = None


@dataclass(frozen=True)
class _Resolved:
    """确认重放解析结果:工具定义与审计域标签(连接器命中覆写为 http)。"""

    tool: ToolDef
    domain: str | None


@dataclass(frozen=True)
class _ConfirmDispatchOutcome:
    """确认流共享骨架(复校→配额→分发)的产出:chat 与任务通道各自映射为终态。"""

    kind: str  # recheck / quota / error / executed
    result: dict[str, object] | None = None
    reason: str | None = None


class ConfirmFlowMixin:
    """确认流用例(组合进 ToolCallService;两通道共享复校骨架)。

    宿主面(_ports 与防御件)以 TYPE_CHECKING 声明承载类型检查,运行时
    由 ToolCallService 提供真实实现。"""

    if TYPE_CHECKING:
        _ports: ToolPorts

        def _dispatch(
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
        ) -> Awaitable[dict[str, object]]: ...

        def _quota_exceeded(
            self, *, tenant_id: str, user_id: str, domain: str | None
        ) -> Awaitable[bool]: ...

        def _resolve_tool(
            self, *, tenant_id: str, name: str
        ) -> Awaitable[tuple[ToolDef | None, bool]]: ...

    async def confirm(
        self,
        *,
        user_id: str,
        confirm_id: str,
        decision: str,
        session_id: str,
    ) -> ConfirmOutcome:
        row = await self._ports.repo.get_for_update(confirm_id)
        # 存在性与归属同形 404(不暴露是哪种);会话归属含租户维度(chat 同构)
        if row is None:
            raise ConfirmNotFound(confirm_id)
        if row.user_id != user_id or not await self._ports.reply.session_owned(
            session_id=session_id, user_id=user_id, tenant_id=row.tenant_id
        ):
            await self._record_forbidden(
                user_id=user_id, row=row, confirm_id=confirm_id, prefix="confirm"
            )
            raise ConfirmNotFound(confirm_id)
        # 幂等:已推进过 → 返回首次决策结果(含首次执行结果反查)
        if row.status != "PENDING_CONFIRM":
            executing = row.status == "EXECUTING"
            result = None if executing else await self._first_execution_result(row)
            return ConfirmOutcome(
                status="error" if executing else _status_to_confirm_out(row.status),
                reason=(
                    "上次执行已开始但结果未确认。请先核实外部操作，再决定是否重新发起。"
                    if executing
                    else "已处理(幂等)"
                ),
                result=result,
            )
        # 过期或用户拒绝:按拒绝语义收口并说明(spec)
        ended = await self._end_without_execution(
            row, user_id=user_id, decision=decision, session_id=session_id
        )
        if ended is not None:
            return ended
        # 复校→配额→分发走共享骨架;本侧只保留会话回执与响应收口
        outcome = await self._recheck_quota_dispatch(
            row, user_id=user_id, confirm_id=confirm_id, prefix="confirm"
        )
        if outcome.kind == "recheck":
            # 复校拒绝说明(spec「六层全量再过一遍」的人工确认适用子集)
            return await self._reject_confirm(
                row, tool_name=row.tool_name, session_id=session_id, reason=outcome.reason or ""
            )
        if outcome.kind == "quota":
            # 超限不落终态:确认保留,窗口重置后可再次确认(幂等收口仍按
            # PENDING 复核)
            await self._ports.reply.append_reply(
                session_id=session_id,
                content=f"操作「{row.tool_name}」暂时无法执行:域配额超限,请稍后再次确认。",
            )
            await self._ports.repo.commit()
            return ConfirmOutcome(status="error", reason="RATE_LIMITED: 域配额超限")
        if outcome.kind == "error":
            await self._ports.reply.append_reply(
                session_id=session_id,
                content=f"操作「{row.tool_name}」执行失败:内部错误,请稍后重试。",
            )
            await self._ports.repo.commit()
            return ConfirmOutcome(status="error", reason=outcome.reason)
        await self._ports.reply.append_reply(
            session_id=session_id,
            content=f"已执行「{row.tool_name}」:{announce_summary(row.tool_name, row.args)}",
        )
        await self._ports.repo.commit()
        return ConfirmOutcome(status="executed", result=outcome.result)

    async def _recheck_quota_dispatch(
        self, row: Any, *, user_id: str, confirm_id: str, prefix: str
    ) -> _ConfirmDispatchOutcome:
        """确认流共享骨架:复校(绑定/权限/参数)→域配额→分发单源执行,
        chat 与任务通道共用此序;两侧只保留各自的终态收口(回执/响应),
        复校序变更只改这一处。"""
        # 确认复校(spec「六层全量再过一遍」的人工确认适用子集):
        # L1 用户-租户绑定复校(挂起后解绑租户则拒)+ L2 权限点复校 +
        # L4 参数复校;L5 限流不适用(人工低频动作),L3 随 L1,L6 即本路径本身
        resolved, recheck = await self._recheck(row, user_id=user_id)
        if recheck is not None:
            return _ConfirmDispatchOutcome(kind="recheck", reason=recheck)
        resolved = cast("_Resolved", resolved)  # 复校无拒绝即有解析结果
        # 确认型工具的域配额在真实出站点判定(执行=确认重放,PENDING
        # 期不消费;提前判定会让 require_confirm 工具整段绕过域配额)
        if await self._quota_exceeded(
            tenant_id=row.tenant_id, user_id=user_id, domain=resolved.domain
        ):
            return _ConfirmDispatchOutcome(kind="quota")
        if resolved.domain == CONNECTOR_DOMAIN or resolved.tool.name.startswith("mcp__"):
            # 先提交执行标记再触发外部动作。进程若在动作后、结果回写前退出，
            # 恢复请求会看到 EXECUTING 并停止重放，避免重复写入。
            await self._ports.repo.mark_status(
                row.id,
                "EXECUTING",
                clear_reason=True,
                error_reason="执行已开始，结果尚未确认；请核实外部操作后再处理。",
            )
            await self._ports.repo.commit()
        try:
            result = await self._dispatch_confirmed(
                resolved.tool, row, user_id=user_id, prefix=prefix
            )
        except Exception as e:  # noqa: BLE001
            log.warning("确认执行异常 confirm=%s: %s", confirm_id, e)
            await self._ports.repo.mark_status(row.id, "ERROR", clear_reason=True)
            return _ConfirmDispatchOutcome(kind="error", reason=str(e)[:200])
        await self._mark_executed(row)
        return _ConfirmDispatchOutcome(kind="executed", result=result)

    async def _end_without_execution(
        self, row: Any, *, user_id: str, decision: str, session_id: str
    ) -> ConfirmOutcome | None:
        """过期/用户拒绝:确认行落终态并回写会话说明;需继续执行的返回 None。"""
        if row.expires_at is not None and row.expires_at < datetime.now(UTC):
            await self._ports.repo.mark_status(row.id, "CONFIRM_EXPIRED", clear_reason=True)
            await self._ports.reply.append_reply(
                session_id=session_id, content=f"操作「{row.tool_name}」的确认已过期,未执行。"
            )
            await self._ports.repo.commit()
            return ConfirmOutcome(status="confirm_expired", reason="确认已过期")
        if decision != "reject":
            return None
        await self._ports.repo.mark_status(row.id, "CONFIRM_REJECTED", clear_reason=True)
        await self._ports.reply.append_reply(
            session_id=session_id, content=f"已取消操作「{row.tool_name}」,未执行任何变更。"
        )
        await self._ports.repo.commit()
        return ConfirmOutcome(status="confirm_rejected", reason="用户拒绝")

    async def _recheck(self, row: Any, *, user_id: str) -> tuple[_Resolved | None, str | None]:
        """确认重放复校(绑定 → 动态解析 → 权限点 → 参数);返回 (已解析工具, 拒绝原因)。
        确认重放同样走动态解析(MCP 写工具确认后不致误拒「权限已变更」);
        连接器写工具确认后同源解析(域标签与配额桶共用)。"""
        await self._ports.repo.assert_bound(user_id=user_id, tenant_id=row.tenant_id)
        tool, connector_hit = await self._resolve_tool(tenant_id=row.tenant_id, name=row.tool_name)
        if tool is None or tool.perm_code not in await self._ports.perms.list_codes(user_id):
            return None, "TOOL_PERMISSION_DENIED"
        return _Resolved(
            tool=tool, domain=tool_domain(row.tool_name, connector_hit)
        ), validate_args(tool, row.args)

    async def _reject_confirm(
        self, row: Any, *, tool_name: str, session_id: str, reason: str
    ) -> ConfirmOutcome:
        """复校未过:确认行置 REJECTED 并回写会话说明。"""
        await self._ports.repo.mark_status(row.id, "REJECTED", clear_reason=True)
        detail = (
            "权限已变更,不再具备执行条件。"
            if reason == "TOOL_PERMISSION_DENIED"
            else "参数校验未过。"
        )
        await self._ports.reply.append_reply(
            session_id=session_id, content=f"操作「{tool_name}」未执行:{detail}"
        )
        await self._ports.repo.commit()
        return ConfirmOutcome(status="rejected", reason=reason)

    async def resolve_for_task(
        self,
        *,
        user_id: str,
        tenant_key: str,
        confirm_id: str,
        decision: str,
    ) -> ToolOutcome:
        """任务通道确认兑现:图从挂起点恢复后,编排经
        内部回调把任务域确认决策兑换为「动作执行/拒绝」观察。

        与 confirm 镜像同一复校顺序(L1 解析+归属→L2 权限→L4 参数→域配额→
        幂等键 dispatch),**刻意不复用不复写 chat 路径**(安全敏感面,
        零回归优先;两侧复校序变更须同改);任务通道无会话,零回复副作用;
        事务归内部端点提交(与 task 内部回调同口径)。"""
        started = time.monotonic()
        # L1:租户解析(与 execute_tool 同口径;解析失败按不存在处理,不落审计)
        try:
            tenant_id = await self._ports.repo.resolve_tenant(tenant_key)
        except TenantNotFound:
            return ToolOutcome(status="ERROR", reason="TENANT_NOT_FOUND")
        row = await self._ports.repo.get_for_update(confirm_id)
        if row is None:
            return ToolOutcome(status="ERROR", reason="CONFIRM_NOT_FOUND")
        if row.user_id != user_id or row.tenant_id != tenant_id:
            await self._record_forbidden(
                user_id=user_id, row=row, confirm_id=confirm_id, prefix="task-confirm"
            )
            return ToolOutcome(status="REJECTED", reason="CONFIRM_FORBIDDEN")
        final = await self._task_terminal_outcome(row, user_id=user_id, decision=decision)
        if final is not None:
            return final
        return await self._run_task_confirmed(
            row, user_id=user_id, confirm_id=confirm_id, started=started
        )

    async def _run_task_confirmed(
        self, row: Any, *, user_id: str, confirm_id: str, started: float
    ) -> ToolOutcome:
        """任务通道确认后段:复校(绑定/权限/参数)→域配额→分发,
        序走共享骨架 _recheck_quota_dispatch;本侧只保留 ToolOutcome 收口。"""
        outcome = await self._recheck_quota_dispatch(
            row, user_id=user_id, confirm_id=confirm_id, prefix="task-confirm"
        )
        if outcome.kind == "recheck":
            await self._ports.repo.mark_status(row.id, "REJECTED", clear_reason=True)
            reason = (
                "TOOL_PERMISSION_DENIED: 权限已变更"
                if outcome.reason == "TOOL_PERMISSION_DENIED"
                else outcome.reason
            )
            return ToolOutcome(status="REJECTED", reason=reason)
        # 超限不落终态:确认保留,窗口重置后可再恢复(幂等收口按 PENDING 复核)
        if outcome.kind == "quota":
            return ToolOutcome(status="ERROR", reason="RATE_LIMITED: 域配额超限,请稍后重试")
        if outcome.kind == "error":
            return ToolOutcome(status="ERROR", reason=outcome.reason)
        return ToolOutcome(
            status="EXECUTED",
            result=outcome.result,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    async def _task_terminal_outcome(
        self, row: Any, *, user_id: str, decision: str
    ) -> ToolOutcome | None:
        """任务通道的终态分支:已决/过期/拒绝直接返回观察,需执行时返回 None。
        已决行反查首次执行结果回填——恢复重放缺结果会诱发模型把同一动作
        当未办再次发起(新确认行=绕过幂等的二次执行)。"""
        if (
            row.status == "PENDING_CONFIRM"
            and row.expires_at is not None
            and row.expires_at < datetime.now(UTC)
        ):
            await self._ports.repo.mark_status(row.id, "CONFIRM_EXPIRED", clear_reason=True)
            return ToolOutcome(status="ERROR", reason="CONFIRM_EXPIRED: 确认已过期")
        if row.status == "PENDING_CONFIRM":
            if decision == "approve":
                return None
            await self._ports.repo.mark_status(row.id, "CONFIRM_REJECTED", clear_reason=True)
            return ToolOutcome(status="REJECTED", reason="用户拒绝该动作,已跳过")
        if row.status == "EXECUTING":
            return ToolOutcome(
                status="ERROR",
                reason="上次执行已开始但结果未确认。请先核实外部操作，再决定是否重新发起。",
            )
        result = await self._first_execution_result(row)
        return ToolOutcome(
            status=cast("ToolStatus", _status_to_confirm_out(row.status).upper()),
            reason="已处理(幂等)",
            result=result,
        )

    # ── 确认流公共小件 ──

    async def _record_forbidden(
        self, *, user_id: str, row: Any, confirm_id: str, prefix: str
    ) -> None:
        """归属拒绝落审计(spec「他人确认被拒」立约)——为尝试者记 REJECTED 新行,
        不触碰原挂起行(防存在性泄漏)。"""
        await self._ports.writer.record(
            ToolAuditEntry(
                trace_id=f"{prefix}-{confirm_id[:24]}",
                user_id=user_id,
                tenant_id=row.tenant_id,
                tool_name=row.tool_name,
                status="REJECTED",
                error_reason="CONFIRM_FORBIDDEN",
            )
        )

    async def _first_execution_result(self, row: Any) -> dict[str, object] | None:
        """已执行确认的首次结果反查(按幂等键找回公告);其余状态无结果。"""
        if row.status != "EXECUTED" or not row.idempotency_key:
            return None
        ann_id = await self._ports.repo.find_announcement(
            tenant_id=row.tenant_id, idempotency_key=row.idempotency_key
        )
        return {"announcement_id": ann_id, "created": False} if ann_id is not None else None

    async def _dispatch_confirmed(
        self, tool: ToolDef, row: Any, *, user_id: str, prefix: str
    ) -> dict[str, object]:
        """确认重放执行(公告 handler 仅用 tenant_id;SQL 类工具不经确认路径)。"""
        return await self._dispatch(
            tool,
            row.args,
            trace_id=f"{prefix}-{row.id[:24]}",
            tenant_key="",
            tenant_id=row.tenant_id,
            user_id=user_id,
            datasource_key="default",
            idem=row.idempotency_key,
        )

    async def _mark_executed(self, row: Any) -> None:
        """执行后重算参数摘要——域 handler 可把执行结果回填入参,
        确认终态行摘要携带执行结果;未回填的既有工具重算值与原摘要一致
        (确定性纯函数),零漂移。"""
        await self._ports.repo.mark_status(
            row.id, "EXECUTED", clear_reason=True, args_digest=args_digest(row.args)
        )


def _status_to_confirm_out(status: str) -> str:
    return {
        "EXECUTED": "executed",
        "EXECUTING": "error",
        "CONFIRM_REJECTED": "confirm_rejected",
        "CONFIRM_EXPIRED": "confirm_expired",
    }.get(status, "rejected")


def announce_summary(tool_name: str, args: dict[str, object]) -> str:
    if tool_name == "create_system_announcement":
        return f"公告「{args.get('title', '')}」已发布。"
    return "执行完成。"

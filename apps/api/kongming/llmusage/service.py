"""llmusage 用例层:可见租户解析与 trace 时间线拼装。

此前问数拼装直住路由层;收拢到 service 后 router 只做依赖注入与 IO 投影。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from kongming.audit.repository import AuditRepository
from kongming.datascope.repository import SqlDataScopeRepo
from kongming.llmusage.repository import SqlLlmUsageRepo
from kongming.toolcall.repository import SqlToolCallRepo


async def visible_tenant_ids(session: AsyncSession, user_id: str) -> list[str] | None:
    """管理面可见租户集:ALL 权限=None(不过滤);其余=绑定 ACTIVE 租户集
    (观测面越权可见性等同数据越权,quality/audit 同款口径)。"""
    repo = SqlLlmUsageRepo(session)
    if await SqlDataScopeRepo(session).user_has_scope_all(user_id=user_id):
        return None
    return await repo.list_bound_tenant_ids(user_id=user_id)


async def trace_timeline(session: AsyncSession, trace_id: str) -> list[dict[str, Any]]:
    """trace 时间线:LLM 调用+工具执行+SQL 执行三路事件按时间升序拼装;
    trace_id 不存在返回空事件流(与审计查询惯例一致)。"""
    events: list[dict[str, Any]] = [
        {
            "kind": "LLM",
            "name": f"{r['model']}/{r['task']}",
            "status": str(r["status"]),
            "tokens": int(r["total_tokens"]),
            "latency_ms": (int(r["latency_ms"]) if r["latency_ms"] is not None else None),
            "ts": r["created_at"],
        }
        for r in await SqlLlmUsageRepo(session).list_by_trace(trace_id=trace_id)
    ]
    events.extend(
        {
            "kind": "TOOL",
            "name": str(r["tool_name"]),
            "status": str(r["status"]),
            "tokens": None,
            "latency_ms": (int(r["duration_ms"]) if r["duration_ms"] is not None else None),
            "ts": r["created_at"],
        }
        for r in await SqlToolCallRepo(session).list_by_trace(trace_id)
    )
    events.extend(
        {
            "kind": "SQL",
            # name=数据源(比 verdict 重复信息更有价值;status 承载 verdict)
            "name": str(r["datasource_key"]),
            "status": str(r["verdict"]),
            "tokens": None,
            "latency_ms": (int(r["duration_ms"]) if r["duration_ms"] is not None else None),
            "ts": r["created_at"],
        }
        for r in await AuditRepository(session).list_sql_by_trace(trace_id)
    )
    # 同刻事件按 kind 次序(LLM<SQL<TOOL 字母序)保证输出确定——跨表 id
    # 不可比,跨表因果序不存在,组间确定性只能由本键补足
    events.sort(key=lambda e: (e["ts"], e["kind"]))
    return events

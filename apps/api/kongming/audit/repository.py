"""audit 查询仓储:sys_sql_audit/sys_oper_log 分页与详情(AuditRepo 端口实现)。

筛选参数全部 CAST(x AS ...) 可空绑定(asyncpg 对 None 的类型推断坑);
倒序 id DESC 时序 tiebreak;行级可见性由 vis_user_id 显式注入,
不依赖通用机制对审计表列做推断。
"""

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.datascope.repository import SqlDataScopeRepo


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def user_has_scope_all(self, *, user_id: str) -> bool:
        """单源判定,见 SqlDataScopeRepo.user_has_scope_all。"""
        return await SqlDataScopeRepo(self._s).user_has_scope_all(user_id=user_id)

    async def workload_tenant_ids(self, *, user_id: str) -> list[str]:
        """查询普通用户所属租户。"""
        rows = await self._s.execute(
            text("SELECT tenant_id FROM public.sys_user_tenant WHERE user_id=CAST(:u AS uuid)"),
            {"u": user_id},
        )
        return [str(value) for value in rows.scalars()]

    async def workload_sample_metadata(
        self,
        *,
        datasource_key: str,
        start_time: datetime,
        end_time: datetime,
        all_tenants: bool,
        tenant_ids: list[str] | None,
    ) -> list[dict[str, object]]:
        """读取样本标识、耗时和 SQL 编码大小。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, tenant_id, duration_ms, "
                        "octet_length(to_json(sql_text)::text) AS sql_json_bytes "
                        "FROM public.sys_sql_audit "
                        "WHERE datasource_key=:d AND verdict='PASS' AND duration_ms IS NOT NULL "
                        "AND created_at >= :st AND created_at < :et "
                        "AND (:all_tenants OR tenant_id = ANY(CAST(:tenant_ids AS uuid[]))) "
                        "ORDER BY created_at, id LIMIT 1001"
                    ),
                    {
                        "d": datasource_key,
                        "st": start_time,
                        "et": end_time,
                        "all_tenants": all_tenants and tenant_ids is None,
                        "tenant_ids": tenant_ids or [],
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    async def workload_samples(
        self,
        *,
        ids: list[str],
        datasource_key: str,
        start_time: datetime,
        end_time: datetime,
        all_tenants: bool,
        tenant_ids: list[str] | None,
    ) -> list[dict[str, object]]:
        """按给定标识和相同筛选条件读取完整样本。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, tenant_id, sql_text, duration_ms FROM public.sys_sql_audit "
                        "WHERE id = ANY(CAST(:ids AS uuid[])) AND datasource_key=:d "
                        "AND verdict='PASS' AND duration_ms IS NOT NULL "
                        "AND created_at >= :st AND created_at < :et "
                        "AND (:all_tenants OR tenant_id = ANY(CAST(:tenant_ids AS uuid[]))) "
                        "ORDER BY array_position(CAST(:ids AS uuid[]), id)"
                    ),
                    {
                        "ids": ids,
                        "d": datasource_key,
                        "st": start_time,
                        "et": end_time,
                        "all_tenants": all_tenants and tenant_ids is None,
                        "tenant_ids": tenant_ids or [],
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    # ============ SQL 审计 ============

    _SQL_COLS = (
        "SELECT a.id, a.trace_id, a.user_id, a.tenant_id, a.datasource_key,"
        " a.question, a.sql_text, a.verdict, a.block_reason, a.row_count,"
        " a.duration_ms, a.created_at, u.nickname AS user_nickname,"
        " u.username AS user_username, t.tenant_key"
        " FROM public.sys_sql_audit a"
        " LEFT JOIN public.sys_user u ON u.id = a.user_id"
        " JOIN public.sys_tenant t ON t.id = a.tenant_id"
    )
    _SQL_WHERE = (
        " WHERE (CAST(:vis AS uuid) IS NULL OR a.user_id = CAST(:vis AS uuid))"
        " AND (CAST(:tid AS text) IS NULL OR a.trace_id = CAST(:tid AS text))"
        " AND (CAST(:uid AS uuid) IS NULL OR a.user_id = CAST(:uid AS uuid))"
        " AND (CAST(:tenant AS uuid) IS NULL OR a.tenant_id = CAST(:tenant AS uuid))"
        " AND (CAST(:verdict AS text) IS NULL OR a.verdict = CAST(:verdict AS text))"
        " AND (CAST(:st AS timestamptz) IS NULL OR a.created_at >= CAST(:st AS timestamptz))"
        " AND (CAST(:et AS timestamptz) IS NULL OR a.created_at < CAST(:et AS timestamptz))"
    )

    async def list_sql_by_trace(self, trace_id: str) -> list[dict[str, Any]]:
        """观测域:trace 时间线 SQL 事件(时间升序稳定序)。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, verdict, duration_ms, datasource_key, created_at"
                        " FROM public.sys_sql_audit WHERE trace_id = :t"
                        " ORDER BY created_at ASC, id ASC"
                    ),
                    {"t": trace_id},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def sql_page(
        self,
        *,
        vis_user_id: str | None,
        trace_id: str | None,
        user_id: str | None,
        tenant_id: str | None,
        verdict: str | None,
        start_time: datetime | None,
        end_time: datetime | None,
        page: int,
        size: int,
    ) -> tuple[int, list[dict[str, object]]]:
        params = {
            "vis": vis_user_id,
            "tid": trace_id,
            "uid": user_id,
            "tenant": tenant_id,
            "verdict": verdict,
            "st": start_time,
            "et": end_time,
            "lim": size,
            "off": (page - 1) * size,
        }
        total = int(
            (
                await self._s.execute(
                    text(
                        "SELECT count(*) FROM public.sys_sql_audit a"  # noqa: S608  # 常量模板,参数化绑定
                        " JOIN public.sys_tenant t ON t.id = a.tenant_id" + self._SQL_WHERE
                    ),
                    params,
                )
            ).scalar_one()
        )
        rows = (
            (
                await self._s.execute(
                    text(
                        self._SQL_COLS
                        + self._SQL_WHERE  # 常量模板,参数化绑定
                        + " ORDER BY a.created_at DESC, a.id DESC LIMIT :lim OFFSET :off"
                    ),
                    params,
                )
            )
            .mappings()
            .all()
        )
        return total, [dict(r) for r in rows]

    async def sql_detail(self, *, audit_id: str) -> dict[str, object] | None:
        row = (
            (
                await self._s.execute(
                    text(self._SQL_COLS + " WHERE a.id = CAST(:id AS uuid)"),  # 常量模板
                    {"id": audit_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else dict(row)

    # ============ 操作日志 ============

    _OPER_WHERE = (
        " WHERE (CAST(:vis AS uuid) IS NULL OR o.user_id = CAST(:vis AS uuid))"
        " AND (CAST(:action AS text) IS NULL OR o.action = CAST(:action AS text))"
        " AND (CAST(:uid AS uuid) IS NULL OR o.user_id = CAST(:uid AS uuid))"
        " AND (CAST(:st AS timestamptz) IS NULL OR o.created_at >= CAST(:st AS timestamptz))"
        " AND (CAST(:et AS timestamptz) IS NULL OR o.created_at < CAST(:et AS timestamptz))"
    )

    async def oper_page(
        self,
        *,
        vis_user_id: str | None,
        action: str | None,
        user_id: str | None,
        start_time: datetime | None,
        end_time: datetime | None,
        page: int,
        size: int,
    ) -> tuple[int, list[dict[str, object]]]:
        params = {
            "vis": vis_user_id,
            "action": action,
            "uid": user_id,
            "st": start_time,
            "et": end_time,
            "lim": size,
            "off": (page - 1) * size,
        }
        total = int(
            (
                await self._s.execute(
                    text("SELECT count(*) FROM public.sys_oper_log o" + self._OPER_WHERE),  # noqa: S608  # 常量模板,参数化绑定
                    params,
                )
            ).scalar_one()
        )
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT o.id, o.user_id, o.action, o.target, o.detail, o.ip,"  # noqa: S608  # 常量模板,参数化绑定
                        " o.created_at, u.nickname AS user_nickname,"
                        " u.username AS user_username"
                        " FROM public.sys_oper_log o"
                        " LEFT JOIN public.sys_user u ON u.id = o.user_id"
                        + self._OPER_WHERE
                        + " ORDER BY o.created_at DESC, o.id DESC LIMIT :lim OFFSET :off"
                    ),
                    params,
                )
            )
            .mappings()
            .all()
        )
        return total, [dict(r) for r in rows]

    # ============ 事务 ============

    async def commit(self) -> None:
        await self._s.commit()

    async def rollback(self) -> None:
        await self._s.rollback()

"""llmusage 仓储:sys_llm_usage 落库与聚合查询 SQL。

无 service 层:本域零业务规则(落库+聚合直读),用例过薄不设 service
(宪法分层「组织」非每层必有;领域规则出现时再引入)。

可见性口径:管理面 summary/page 按调用者 data_scope 收敛——ALL=全量,
其余档=绑定 ACTIVE 租户集(tenant_ids 参数,None=不过滤;收敛在 router
编排完成)。trend/timeline 刻意全局:趋势无租户维度输出,时间线按
trace_id 排查(观测查询,与 audit 同口径)。
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.db import uuid7


class SqlLlmUsageRepo:
    def __init__(self, s: AsyncSession) -> None:
        self._s = s

    async def resolve_tenants(self, tenant_keys: set[str]) -> dict[str, str]:
        """tenant_key → tenant_id 批量反解(ACTIVE);未命中不进字典(调用方记 NULL)。"""
        if not tenant_keys:
            return {}
        rows = (
            await self._s.execute(
                text(
                    "SELECT id, tenant_key FROM public.sys_tenant"
                    " WHERE tenant_key = ANY(:ks) AND status = 'ACTIVE'"
                ),
                {"ks": list(tenant_keys)},
            )
        ).all()
        return {str(r.tenant_key): str(r.id) for r in rows}

    async def insert_batch(self, records: list[dict[str, Any]]) -> list[str]:
        """批量落库(幂等:行 ID 取 agent 生成的 record_id);返回实际插入的行 ID。

        重投同一 record_id 不新增行(ON CONFLICT DO NOTHING),调用方据此只为
        首次落库的 via=direct 记录生成控制事件。
        """
        inserted: list[str] = []
        for r in records:
            rid = str(r.get("id") or uuid7())
            res = await self._s.execute(
                text(
                    "INSERT INTO public.sys_llm_usage"
                    " (id, trace_id, tenant_id, model, task, prompt_tokens,"
                    "  completion_tokens, total_tokens, latency_ms, status, protocol, via)"
                    " VALUES (:id, :trace_id, CAST(:tenant_id AS uuid), :model, :task,"
                    "         :pt, :ct, :tt, :latency_ms, :status, :proto, :via)"
                    " ON CONFLICT (id) DO NOTHING"
                    " RETURNING id"
                ),
                {
                    "id": rid,
                    "trace_id": r.get("trace_id"),
                    "tenant_id": r.get("tenant_id"),
                    "model": r["model"],
                    "task": r["task"],
                    "pt": r.get("prompt_tokens", 0),
                    "ct": r.get("completion_tokens", 0),
                    "tt": r.get("total_tokens", 0),
                    "latency_ms": r.get("latency_ms"),
                    "status": r.get("status") or "SUCCESS",
                    "proto": r.get("protocol"),
                    "via": r.get("via") or "unknown",
                },
            )
            if res.scalar_one_or_none() is not None:
                inserted.append(rid)
        await self._s.commit()
        return inserted

    async def insert_bot_usage_batch(
        self, records: list[dict[str, Any]], *, tenant_id: str, bot_id: str
    ) -> list[str]:
        """同步保存 Bot 请求用量，tenant_id 和 bot_id 取自 API key 绑定。

        record_id 作行 ID(id 主键或 trace_id+seq 唯一索引冲突均跳过)；返回实际
        插入的行 ID,供调用方只为首次落库的 via=direct 记录生成控制事件。
        """
        inserted: list[str] = []
        for r in records:
            rid = str(r.get("record_id") or uuid7())
            res = await self._s.execute(
                text(
                    "INSERT INTO public.sys_llm_usage"
                    " (id, trace_id, tenant_id, bot_id, model, task, prompt_tokens,"
                    "  completion_tokens, total_tokens, seq, latency_ms, status, protocol, via)"
                    " VALUES (:id, :trace_id, CAST(:tenant_id AS uuid),"
                    "         CAST(:bot_id AS uuid), :model, :task,"
                    "         :pt, :ct, :tt, :seq, :latency_ms, :status, :proto, :via)"
                    " ON CONFLICT DO NOTHING"
                ),
                {
                    "id": rid,
                    "trace_id": r.get("trace_id"),
                    "tenant_id": tenant_id,
                    "bot_id": bot_id,
                    "model": r["model"],
                    "task": r["task"],
                    "pt": r.get("prompt_tokens", 0),
                    "ct": r.get("completion_tokens", 0),
                    "tt": r.get("total_tokens", 0),
                    "seq": int(r.get("seq", 0) or 0),
                    "latency_ms": r.get("latency_ms"),
                    "status": r.get("status") or "SUCCESS",
                    "proto": r.get("protocol"),
                    "via": r.get("via") or "unknown",
                },
            )
            if getattr(res, "rowcount", 0):
                inserted.append(rid)
        await self._s.commit()
        return inserted

    async def summary(
        self,
        *,
        start: object = None,
        end: object = None,
        protocol: str | None = None,
        tenant_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """按租户+模型+任务聚合(时间范围可选;tenant 未反解归 unknown)。
        补失败次数与延迟统计——延迟仅 SUCCESS 且 latency_ms 非空参与
        (失败耗时语义归时间线,聚合指标保持成功口径干净;无样本组 avg 为
        None、max 为 None)。protocol 为过滤型筛选(不新增分组键)
        ——同名模型跨协议条目流量可拆分,不过滤时与现状逐字一致。
        tenant_ids 非 None=可见性收敛至绑定租户集(空列表=空集)。"""
        conditions = ["1=1"]
        params: dict[str, object] = {}
        if start:
            conditions.append("u.created_at >= :start")
            params["start"] = start
        if end:
            conditions.append("u.created_at < :end")
            params["end"] = end
        if protocol:
            conditions.append("u.protocol = :protocol")
            params["protocol"] = protocol
        if tenant_ids is not None:
            conditions.append("u.tenant_id = ANY(CAST(:t_ids AS uuid[]))")
            params["t_ids"] = tenant_ids
        where = " AND ".join(conditions)
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT COALESCE(t.tenant_key, 'unknown') AS tenant_key,"  # noqa: S608  # 多行拼接含 f-string(条件片段常量)
                        "       u.model, u.task, count(*) AS calls,"
                        "       count(*) FILTER (WHERE u.status = 'ERROR') AS calls_error,"
                        "       sum(u.prompt_tokens) AS prompt_tokens,"
                        "       sum(u.completion_tokens) AS completion_tokens,"
                        "       sum(u.total_tokens) AS total_tokens,"
                        "       round(avg(u.latency_ms) FILTER"
                        "         (WHERE u.status = 'SUCCESS' AND u.latency_ms IS NOT NULL))"
                        "         ::integer AS latency_ms_avg,"
                        "       max(u.latency_ms) FILTER"
                        "         (WHERE u.status = 'SUCCESS' AND u.latency_ms IS NOT NULL)"
                        "         AS latency_ms_max"
                        " FROM public.sys_llm_usage u"
                        " LEFT JOIN public.sys_tenant t ON t.id = u.tenant_id"
                        f" WHERE {where}"  # 条件片段为常量
                        " GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
                    ),
                    params,
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def trend(self, *, days: int) -> list[dict[str, Any]]:
        """按天趋势(最近 days 天,含今天;Asia/Shanghai 日历日分桶
        逐天补零——月聚合时区先例,窗口边界与分桶必须同口径)。
        JOIN 附窗口下界范围谓词(created_at 可裸走时间索引);
        范围条件 MUST 在 ON 内而非 WHERE——WHERE 会把无匹配的补零桶过滤掉。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        "WITH bounds AS ("
                        "  SELECT (date_trunc('day', now() AT TIME ZONE 'Asia/Shanghai')"
                        "          ::date - (:days - 1)) AS start_d,"
                        "         date_trunc('day', now() AT TIME ZONE 'Asia/Shanghai')"
                        "           ::date AS end_d"
                        "), day_series AS ("
                        "  SELECT generate_series(b.start_d, b.end_d, '1 day')::date AS d,"
                        "         b.start_d"
                        "  FROM bounds b"
                        ")"
                        "SELECT to_char(ds.d, 'YYYY-MM-DD') AS date,"
                        "       count(u.id) AS calls,"
                        "       count(u.id) FILTER (WHERE u.status = 'ERROR') AS calls_error,"
                        "       COALESCE(sum(u.total_tokens), 0) AS total_tokens"
                        " FROM day_series ds"
                        " LEFT JOIN public.sys_llm_usage u"
                        "   ON date_trunc('day', u.created_at AT TIME ZONE 'Asia/Shanghai')"
                        "      ::date = ds.d"
                        "  AND u.created_at >= ds.start_d::timestamp"
                        "      AT TIME ZONE 'Asia/Shanghai'"
                        " GROUP BY ds.d ORDER BY ds.d"
                    ),
                    {"days": days},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def page(
        self,
        *,
        limit: int,
        offset: int,
        model: str | None = None,
        task: str | None = None,
        status: str | None = None,
        trace_id: str | None = None,
        tenant_id: str | None = None,
        protocol: str | None = None,
        tenant_ids: list[str] | None = None,
    ) -> tuple[int, list[dict[str, Any]]]:
        """明细分页(created_at 倒序;model/task/status/trace_id/tenant 筛选)。
        protocol 过滤 + 行含 protocol 列(null 行原样返回不炸)。
        返回 (total, rows);tenant 未反解归 unknown(展示口径);租户筛选经
        u.tenant_id 直滤——该租户全部行均返回,含 tenant_key 反解失败展示为
        unknown 的行(展示 unknown ≠ 无 tenant_id)。
        tenant_ids 非 None=可见性收敛至绑定租户集(空列表=空集),与显式
        tenant_id 筛选取交集。"""
        conditions = ["1=1"]
        params: dict[str, object] = {"limit": limit, "offset": offset}
        if model:
            conditions.append("u.model = :model")
            params["model"] = model
        if task:
            conditions.append("u.task = :task")
            params["task"] = task
        if status:
            conditions.append("u.status = :status")
            params["status"] = status
        if trace_id:
            conditions.append("u.trace_id = :trace_id")
            params["trace_id"] = trace_id
        if tenant_id:
            conditions.append("u.tenant_id = CAST(:tenant_id AS uuid)")
            params["tenant_id"] = tenant_id
        if protocol:
            conditions.append("u.protocol = :protocol")
            params["protocol"] = protocol
        if tenant_ids is not None:
            conditions.append("u.tenant_id = ANY(CAST(:t_ids AS uuid[]))")
            params["t_ids"] = tenant_ids
        where = " AND ".join(conditions)
        total = int(
            (
                await self._s.execute(
                    text(
                        "SELECT count(*) FROM public.sys_llm_usage u"  # noqa: S608  # 条件片段为常量
                        f" WHERE {where}"
                    ),
                    params,
                )
            ).scalar_one()
        )
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT u.id, u.trace_id,"  # noqa: S608  # 多行拼接含 f-string(条件片段常量)
                        " COALESCE(t.tenant_key, 'unknown') AS tenant_key,"
                        " u.model, u.task, u.status, u.bot_id,"
                        " u.prompt_tokens, u.completion_tokens, u.total_tokens,"
                        " u.latency_ms, u.created_at, u.protocol"
                        " FROM public.sys_llm_usage u"
                        f" LEFT JOIN public.sys_tenant t ON t.id = u.tenant_id WHERE {where}"
                        " ORDER BY u.created_at DESC, u.id DESC"
                        " LIMIT :limit OFFSET :offset"
                    ),
                    params,
                )
            )
            .mappings()
            .all()
        )
        return total, [dict(r) for r in rows]

    async def list_by_trace(self, *, trace_id: str) -> list[dict[str, Any]]:
        """trace 时间线 LLM 事件(时间升序;稳定序 tiebreak=id)。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT model, task, status, prompt_tokens, completion_tokens,"
                        " total_tokens, latency_ms, created_at"
                        " FROM public.sys_llm_usage WHERE trace_id = :tid"
                        " ORDER BY created_at ASC, id ASC"
                    ),
                    {"tid": trace_id},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def list_bound_tenant_ids(self, *, user_id: str) -> list[str]:
        """查询方绑定租户全集(ACTIVE;非 ALL 权限方的收敛源——观测面越权
        可见性等同数据越权,quality/audit 同款口径)。"""
        rows = (
            await self._s.execute(
                text(
                    "SELECT t.id FROM public.sys_tenant t"
                    " JOIN public.sys_user_tenant ut ON ut.tenant_id = t.id"
                    " WHERE ut.user_id = :u AND t.status = 'ACTIVE'"
                ),
                {"u": user_id},
            )
        ).all()
        return [str(r[0]) for r in rows]

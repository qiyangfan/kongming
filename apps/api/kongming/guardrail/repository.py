"""guardrail 仓储:sys_guardrail_audit / sys_guardrail_rule 的 SQL 落地。

审计写入=独立短事务(失败仅 error 日志不阻断,与既有审计同范式);
失败记录进进程内有界重试队列补偿重写,丢弃计数经 stats() 暴露。
配置覆盖读写走请求会话。
"""

import asyncio
import logging
from collections import deque
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from kongming.guardrail.service import GuardrailService

from kongming.db import get_sessionmaker, uuid7

log = logging.getLogger(__name__)

_DIGEST_MAX = 500  # content_digest 截断
_RETRY_MAX = 100  # 重试队列上限,满则丢最旧并累加丢弃计数
_RETRY_INTERVAL = 5.0  # 后台补偿循环间隔(秒)

# 进程级单例状态:重试队列与丢弃计数跨实例共享(护栏审计写入全走 SqlGuardrailAuditWriter)
_RETRY_QUEUE: deque[dict[str, Any]] = deque(maxlen=_RETRY_MAX)
_audit_dropped = 0
_flush_task: asyncio.Task[None] | None = None


def _enqueue_retry(params: dict[str, Any]) -> None:
    """失败参数入重试队列,满则丢最旧并累加丢弃计数,并保证补偿循环在跑。"""
    global _audit_dropped, _flush_task
    if len(_RETRY_QUEUE) == _RETRY_QUEUE.maxlen:
        _RETRY_QUEUE.popleft()
        _audit_dropped += 1
    _RETRY_QUEUE.append(params)
    if _flush_task is None or _flush_task.done():
        _flush_task = asyncio.get_running_loop().create_task(_flush_loop())


async def _flush_loop() -> None:
    """后台补偿循环:逐条重写队列内审计,写成功出队,失败留在队首等下轮。"""
    while _RETRY_QUEUE:
        params = _RETRY_QUEUE[0]
        if await _try_insert(params):
            _RETRY_QUEUE.popleft()
        else:
            break
        await asyncio.sleep(0)
    await asyncio.sleep(_RETRY_INTERVAL)


async def _try_insert(params: dict[str, Any]) -> bool:
    """单次落库尝试(独立短事务);成功 True,任何异常 False 不外抛。"""
    try:
        async with get_sessionmaker()() as s:
            await s.execute(
                text(
                    "INSERT INTO public.sys_guardrail_audit"
                    " (id, trace_id, user_id, tenant_id, guardrail_type,"
                    "  rule_name, action, content_digest)"
                    " VALUES (:id, :trace_id, :user_id, :tenant_id, :gt,"
                    "         :rn, :act, :cd)"
                ),
                params,
            )
            await s.commit()
    except Exception:  # noqa: BLE001  # 审计落库总闸:任何失败都收敛为 False 走重试队列
        return False
    return True


class SqlGuardrailAuditWriter:
    async def record(
        self,
        *,
        trace_id: str,
        user_id: str | None,
        tenant_id: str,
        guardrail_type: str,
        rule_name: str,
        action: str,
        content_digest: str,
    ) -> None:
        params: dict[str, Any] = {
            "id": str(uuid7()),
            "trace_id": trace_id[:64],
            "user_id": user_id,
            "tenant_id": tenant_id,
            "gt": guardrail_type,
            "rn": rule_name,
            "act": action,
            "cd": content_digest[:_DIGEST_MAX],
        }
        if not await _try_insert(params):
            # 不在 except 块内,栈帧已失,用 error 级带 trace 定位
            log.error("护栏审计写入失败,已入重试队列 trace_id=%s", trace_id)
            _enqueue_retry(params)

    @staticmethod
    def stats() -> dict[str, int | str]:
        """护栏审计写入健康度快照:队列积压与累计丢弃数,供 /healthz 暴露。"""
        return {
            "guardrail_audit_retry_pending": len(_RETRY_QUEUE),
            "guardrail_audit_retry_dropped_total": _audit_dropped,
        }


class SqlGuardrailRepo(SqlGuardrailAuditWriter):
    """规则覆盖读写 + 护栏审计写入(一个会话级仓储同时满足两个端口)。"""

    def __init__(self, s: AsyncSession) -> None:
        self._s = s

    async def record(
        self,
        *,
        trace_id: str,
        user_id: str | None,
        tenant_id: str,
        guardrail_type: str,
        rule_name: str,
        action: str,
        content_digest: str,
    ) -> None:
        """审计写入走模块级独立短事务(不占请求会话),与端口契约一致。"""
        await SqlGuardrailAuditWriter.record(
            self,
            trace_id=trace_id,
            user_id=user_id,
            tenant_id=tenant_id,
            guardrail_type=guardrail_type,
            rule_name=rule_name,
            action=action,
            content_digest=content_digest,
        )

    async def list_overrides(self) -> dict[str, dict[str, Any]]:
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT rule_name, enabled, action, threshold, updated_by, updated_at"
                        " FROM public.sys_guardrail_rule"
                    )
                )
            )
            .mappings()
            .all()
        )
        return {str(r["rule_name"]): dict(r) for r in rows}

    async def upsert_override(
        self,
        *,
        rule_name: str,
        enabled: bool,
        action: str | None,
        threshold: int | None,
        updated_by: str,
    ) -> None:
        await self._s.execute(
            text(
                "INSERT INTO public.sys_guardrail_rule"
                " (rule_name, enabled, action, threshold, updated_by, updated_at)"
                " VALUES (:n, :e, CAST(:a AS varchar), :t, :u, now())"
                " ON CONFLICT (rule_name) DO UPDATE SET"
                " enabled = :e,"
                " action = COALESCE(CAST(:a AS varchar), public.sys_guardrail_rule.action),"
                " threshold = COALESCE(:t, public.sys_guardrail_rule.threshold),"
                " updated_by = :u, updated_at = now()"  # None=不触动既有覆盖
            ),
            {"n": rule_name, "e": enabled, "a": action, "t": threshold, "u": updated_by},
        )
        await self._s.commit()

    async def page_audit(
        self,
        *,
        page: int,
        size: int,
        guardrail_type: str | None = None,
        rule_name: str | None = None,
        action: str | None = None,
        user_id: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions = ["1=1"]
        params: dict[str, Any] = {}
        if guardrail_type:
            conditions.append("guardrail_type = :gt")
            params["gt"] = guardrail_type
        if rule_name:
            conditions.append("rule_name = :rn")
            params["rn"] = rule_name
        if action:
            conditions.append("action = :act")
            params["act"] = action
        if user_id:
            conditions.append("user_id = :uid")
            params["uid"] = user_id
        if start:
            conditions.append("created_at >= :start")
            params["start"] = start
        if end:
            conditions.append("created_at < :end")
            params["end"] = end
        where = " AND ".join(conditions)
        total = (
            await self._s.execute(
                text(  # 条件片段为常量
                    f"SELECT count(*) FROM public.sys_guardrail_audit WHERE {where}"  # noqa: S608  # 条件片段为常量
                ),
                params,
            )
        ).scalar_one()
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, trace_id, user_id, tenant_id, guardrail_type,"  # noqa: S608  # 多行拼接含 f-string(条件片段常量)
                        "       rule_name, action, content_digest, created_at"
                        f" FROM public.sys_guardrail_audit WHERE {where}"
                        " ORDER BY created_at DESC, id DESC LIMIT :limit OFFSET :offset"
                    ),
                    {**params, "limit": size, "offset": (page - 1) * size},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows], int(total)


def open_guardrail_service(s: AsyncSession) -> "GuardrailService":
    """装配 GuardrailService 的单点工厂:九处调用点共用,新增构造参数只改这里。"""
    from kongming.guardrail.service import GuardrailService

    return GuardrailService(SqlGuardrailRepo(s), SqlGuardrailAuditWriter())

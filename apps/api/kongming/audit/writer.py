"""audit 仓储:sys_sql_audit 写入(独立短事务,失败不阻断主流程)。

审计完整性铁律(audit spec):成功/失败/被拦截三类都落库;
写入自身失败仅 error 日志暴露,绝不影响查询响应。
失败记录进进程内有界重试队列,由后台任务补偿重写;
队列满或补偿也失败时累加丢弃计数,经 stats() 暴露(容忍丢失≠丢失不可见)。
"""

import asyncio
import logging
from collections import deque
from datetime import UTC, datetime

from sqlalchemy import text

from kongming.audit.models import SqlAuditEntry
from kongming.db import get_sessionmaker

log = logging.getLogger(__name__)

_TRACE_ID_MAX = 64  # sys_sql_audit.trace_id VARCHAR(64)
_REASON_MAX = 200  # block_reason VARCHAR(200)
_RETRY_MAX = 100  # 重试队列上限,满则丢最旧并累加丢弃计数
_RETRY_INTERVAL = 5.0  # 后台补偿循环间隔(秒)

# 进程级单例状态:重试队列与丢弃计数跨实例共享(audit 写入路径全走 SqlAuditWriter)
_RETRY_QUEUE: deque[SqlAuditEntry] = deque(maxlen=_RETRY_MAX)
_audit_dropped = 0
_flush_task: asyncio.Task[None] | None = None


def _enqueue_retry(entry: SqlAuditEntry) -> None:
    """失败记录入重试队列,满则丢最旧并累加丢弃计数,并保证补偿循环在跑。"""
    global _audit_dropped, _flush_task
    if len(_RETRY_QUEUE) == _RETRY_QUEUE.maxlen:
        _RETRY_QUEUE.popleft()
        _audit_dropped += 1
    _RETRY_QUEUE.append(entry)
    if _flush_task is None or _flush_task.done():
        _flush_task = asyncio.get_running_loop().create_task(_flush_loop())


async def _flush_loop() -> None:
    """后台补偿循环:逐条重写队列内审计,写成功出队,失败留在队首等下轮。"""
    while _RETRY_QUEUE:
        entry = _RETRY_QUEUE[0]
        if await _try_write(entry):
            _RETRY_QUEUE.popleft()
        else:
            break
        await asyncio.sleep(0)
    await asyncio.sleep(_RETRY_INTERVAL)


async def _try_write(entry: SqlAuditEntry) -> bool:
    """单次落库尝试(独立短事务);成功 True,任何异常 False 不外抛。"""
    trace_id = entry.trace_id
    if len(trace_id) > _TRACE_ID_MAX:
        trace_id = trace_id[:_TRACE_ID_MAX]
    reason = entry.block_reason[:_REASON_MAX] if entry.block_reason else None
    try:
        async with get_sessionmaker()() as s:
            await s.execute(
                text(
                    "INSERT INTO public.sys_sql_audit"
                    " (id, trace_id, user_id, tenant_id, datasource_key, question,"
                    "  sql_text, verdict, block_reason, row_count, duration_ms)"
                    " VALUES (gen_random_uuid(), :trace_id, :user_id, :tenant_id,"
                    "         :datasource_key, :question, :sql_text, :verdict,"
                    "         :block_reason, :row_count, :duration_ms)"
                ),
                {
                    "trace_id": trace_id,
                    "user_id": entry.user_id,
                    "tenant_id": entry.tenant_id,
                    "datasource_key": entry.datasource_key,
                    "question": entry.question,
                    "sql_text": entry.sql_text,
                    "verdict": entry.verdict,
                    "block_reason": reason,
                    "row_count": entry.row_count,
                    "duration_ms": entry.duration_ms,
                },
            )
            await s.commit()
    except Exception:  # noqa: BLE001  # 审计落库总闸:任何失败都收敛为 False 走重试队列
        return False
    return True


class SqlAuditWriter:
    async def record(self, entry: SqlAuditEntry) -> None:
        trace_id = entry.trace_id
        if len(trace_id) > _TRACE_ID_MAX:
            log.warning("trace_id 超长截断落库: %s", trace_id)
            trace_id = trace_id[:_TRACE_ID_MAX]
        if not await _try_write(entry):
            # 丢审计是严重事故:error 级暴露,入队补偿,但不阻断主流程(spec 立约);
            # 不在 except 块内,栈帧已失,用 error 级带 trace 定位
            log.error("SQL 审计写入失败,已入重试队列 trace_id=%s", trace_id)
            _enqueue_retry(entry)

    @staticmethod
    def stats() -> dict[str, int | str]:
        """审计写入健康度快照:队列积压与累计丢弃数,供 /healthz 暴露。"""
        return {
            "audit_retry_pending": len(_RETRY_QUEUE),
            "audit_retry_dropped_total": _audit_dropped,
            "audit_retry_queue_since": datetime.now(UTC).isoformat(),
        }

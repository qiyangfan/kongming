"""LLM 用量记录:稳定 ID、请求级收集器与后台上报调度。

收集器在场时用量随响应返回(由 API 同步落库);否则 fire-and-forget 上报,
失败只记日志、不影响模型响应。每条记录带 record_id(API 幂等行 ID)与
出口归因 via(只写用量,不参与路由)。
"""

import asyncio
import contextvars
import logging
import os
import time
import uuid
from collections.abc import Callable, Coroutine, Generator
from contextlib import contextmanager
from typing import Any, Literal, cast

log = logging.getLogger(__name__)

Reporter = Callable[[list[dict[str, object]]], Coroutine[Any, Any, None]]

# Bot 请求内收集用量并随响应返回;收集器启用时不做后台上报,避免重复记录。
USAGE_COLLECTOR: contextvars.ContextVar[list[dict[str, object]] | None] = contextvars.ContextVar(
    "km_usage_collector", default=None
)

# 后台上报任务强引用集(防 GC;完成即摘)
_BACKGROUND_REPORTS: set[object] = set()


def next_record_id() -> str:
    """用量记录稳定 ID(UUIDv7;API 以它作行主键做幂等重投)。"""
    ts = int(time.time() * 1000)
    raw = bytearray(os.urandom(16))
    raw[0:6] = ts.to_bytes(6, "big")
    raw[6] = (raw[6] & 0x0F) | 0x70
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def set_usage_collector(
    collector: list[dict[str, object]],
) -> contextvars.Token[list[dict[str, object]] | None]:
    return USAGE_COLLECTOR.set(collector)


def reset_usage_collector(token: contextvars.Token[list[dict[str, object]] | None]) -> None:
    USAGE_COLLECTOR.reset(token)


@contextmanager
def collect_usage() -> Generator[list[dict[str, object]]]:
    """开辟一段用量收集上下文:with 期间产生的用量记录落入 yielded 清单。"""
    collector: list[dict[str, object]] = []
    token = set_usage_collector(collector)
    try:
        yield collector
    finally:
        reset_usage_collector(token)


def usage_of(collector: list[dict[str, object]]) -> dict[str, object]:
    """汇总收集清单 → 用量小计(llm_calls 条数 + total_tokens 求和)。"""
    return {
        "llm_calls": len(collector),
        "total_tokens": sum(int(cast("int", r.get("total_tokens") or 0)) for r in collector),
    }


def usage_summary(collector: list[dict[str, object]], *, elapsed_ms: int) -> dict[str, object]:
    """用量汇总(prompt/completion 分列 + 调用数 + 时长;报告面消费)。"""

    def _num(key: str) -> int:
        return sum(int(cast("int", r.get(key) or 0)) for r in collector)

    return {
        "llm_calls": len(collector),
        "prompt_tokens": _num("prompt_tokens"),
        "completion_tokens": _num("completion_tokens"),
        "elapsed_ms": elapsed_ms,
    }


def report_usage(
    reporter: Reporter | None,
    *,
    task: str,
    model: str,
    trace_id: str | None,
    tenant_key: str | None,
    usage: object | None,
    status: Literal["SUCCESS", "ERROR"],
    latency_ms: int | None,
    protocol: str,
    via: str,
) -> None:
    """组装一条用量记录:收集器优先,否则调度后台上报(失败只记日志)。"""
    record: dict[str, object] = {
        # 稳定行 ID:API 幂等落库,重投同一条记录不重复计数
        "record_id": next_record_id(),
        "trace_id": trace_id,
        "tenant_key": tenant_key,
        "model": model,
        "task": task,
        "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
        "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
        "status": status,
        "latency_ms": latency_ms,
        "protocol": protocol,  # api 侧落库(内部契约,不进 OpenAPI)
        "via": via,  # 出口归因:muniu|direct|unknown(API 只为 direct 生成控制事件)
    }
    collector = USAGE_COLLECTOR.get()
    if collector is not None:
        collector.append({**record, "seq": len(collector)})
        return
    if reporter is None:
        return
    try:
        task_obj = asyncio.create_task(reporter([record]))
        _BACKGROUND_REPORTS.add(task_obj)
        task_obj.add_done_callback(_BACKGROUND_REPORTS.discard)
    except Exception:
        log.warning("usage 上报调度失败(不阻断)", exc_info=True)

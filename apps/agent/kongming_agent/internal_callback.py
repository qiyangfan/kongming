"""内部 LLM 回调端点骨架(/internal/* 判读端点共用)。

调用 → 领域错误降级 → 成功映射;失败不抛 5xx 的契约由 on_error 承载。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

log = logging.getLogger(__name__)


async def llm_callback[T, R](
    fn: Callable[[], Awaitable[T]],
    on_error: Callable[[], R],
    on_success: Callable[[T], R],
) -> R:
    """内部 LLM 回调端点骨架:调用 → 领域错误降级 → 成功映射。

    领域层已把可预期失败收敛为各自 Error 类型;此处统一降级,
    意外异常同口径(api 侧只认降级字段),但日志留痕便于排障。"""
    try:
        out = await fn()
    except Exception:
        log.exception("内部 LLM 回调执行异常")
        return on_error()
    return on_success(out)

"""进程内后台任务的统一创建入口。

三处历史各自持强引用集(report/task/stream),行为同构:fire-and-forget
创建 + 持强引用防 GC + 完成即摘。收敛到 db 侧单点后,新增后台任务不再
复制引用集样板;各域有特殊生命周期(如流任务需句柄回传)仍可用本函数。
"""

import asyncio
from collections.abc import Coroutine
from typing import Any

_TASKS: set["asyncio.Task[None]"] = set()


def spawn_background(coro: Coroutine[Any, Any, Any]) -> "asyncio.Task[None]":
    """创建后台任务并强引用到完成(防 GC);调用方不 await。"""
    task = asyncio.get_running_loop().create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task

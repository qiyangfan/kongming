"""后台有界重试队列的公共消费循环。"""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable


async def flush_retry_queue[T](
    queue: deque[T], write: Callable[[T], Awaitable[bool]], *, interval: float
) -> None:
    """逐条写入队列;失败项保留并在间隔后重试,队列清空后退出。"""
    while queue:
        entry = queue[0]
        if await write(entry):
            queue.popleft()
            await asyncio.sleep(0)
        else:
            await asyncio.sleep(interval)

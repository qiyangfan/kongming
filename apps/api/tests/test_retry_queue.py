"""验证后台写入队列在单次失败后仍会继续重试。"""

import asyncio
from collections import deque

import pytest

from kongming.retry_queue import flush_retry_queue


async def test_failed_entry_is_retried_until_write_succeeds() -> None:
    """失败项保留在队首,间隔后再次写入并在成功后出队。"""
    queue = deque(["audit-entry"])
    attempts = 0
    recovered = asyncio.Event()

    async def write(_entry: str) -> bool:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return False
        recovered.set()
        return True

    task = asyncio.create_task(flush_retry_queue(queue, write, interval=0.001))
    try:
        await asyncio.wait_for(recovered.wait(), timeout=0.2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert attempts == 2
    assert not queue

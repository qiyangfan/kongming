"""重看缓存端口(design D2/D3):并按 trace 帧留底、偏移回放与阻塞续读。

域端口零框架依赖;Redis 实现在 `kongming.chat.redis_replay`(组合根装配)。
"""

from collections.abc import AsyncIterator
from typing import Protocol

REPLAY_MAXLEN = 1000  # XADD 近似封顶(帧本有体积上界;TTL 兜底)


class ReplayStore(Protocol):
    """单轮公开帧缓存:写入失败只降级,不反噬直播主路径。"""

    async def append(self, trace_id: str, payload: str) -> None:
        """追加一条公开帧载荷(信封 JSON);失败由实现吞掉并告警。"""
        ...

    async def finish(self, trace_id: str) -> None:
        """终态后设置宽限 TTL(键保留至过期)。"""
        ...

    async def delete(self, trace_id: str) -> None:
        """立即删除(崩溃收尾清键;失败只告警)。"""
        ...

    async def exists(self, trace_id: str) -> bool:
        """缓存是否仍在(重看端点 404 判据之一)。"""
        ...

    async def read(self, trace_id: str, after: str | None) -> list[tuple[str, str]]:
        """按偏移回放已有帧(after 为上一次收到的 entry id,独占)。"""
        ...

    def tail(self, trace_id: str, after: str | None) -> AsyncIterator[tuple[str, str] | None]:
        """阻塞续读;None=心跳超时(调用方发注释行),缓存消失即结束。"""
        ...

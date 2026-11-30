"""重看缓存的 Redis 实现:Redis Stream(每 trace 一键)承载回放与阻塞续读。

键 `chat:replay:{trace_id}`;镜像失败只告警(直播主路径零依赖 Redis);
终态后 `EXPIRE` 宽限期,过期即回落历史回查。
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import cast

from redis.asyncio import Redis

from kongming.chat.replay import REPLAY_MAXLEN

log = logging.getLogger(__name__)

_KEY_PREFIX = "chat:replay:"
_BLOCK_MS = 15_000  # 与直播心跳同频
_OP_TIMEOUT_SEC = 1.0  # 单次读写上限:Redis 假死不拖住直播帧/终态下发
_WRITE_COOLDOWN_SEC = 30.0  # 写失败/超时后熔断窗口内跳过镜像(直播零等待)


def _key(trace_id: str) -> str:
    return f"{_KEY_PREFIX}{trace_id}"


class RedisReplayStore:
    """ReplayStore 端口实现(单实例 Redis 客户端;decode_responses=True)。"""

    def __init__(self, redis: Redis, ttl_sec: int) -> None:
        self._r = redis
        self._ttl = ttl_sec
        self._writes_disabled_until = 0.0

    def _writes_available(self) -> bool:
        return time.monotonic() >= self._writes_disabled_until

    def _disable_writes(self) -> None:
        self._writes_disabled_until = time.monotonic() + _WRITE_COOLDOWN_SEC

    async def append(self, trace_id: str, payload: str) -> None:
        """XADD 单帧;失败/超时只告警并短暂熔断(不影响直播与落库)。"""
        if not self._writes_available():
            return
        try:
            async with asyncio.timeout(_OP_TIMEOUT_SEC):
                await self._r.xadd(
                    _key(trace_id), {"f": payload}, maxlen=REPLAY_MAXLEN, approximate=True
                )
        except Exception:
            self._disable_writes()
            log.warning(
                "重看缓存写入失败(熔断 %.0fs) trace_id=%s",
                _WRITE_COOLDOWN_SEC,
                trace_id,
                exc_info=True,
            )

    async def finish(self, trace_id: str) -> None:
        """终态后设置宽限 TTL;键不存在/失败/熔断中都只告警。"""
        if not self._writes_available():
            return
        try:
            async with asyncio.timeout(_OP_TIMEOUT_SEC):
                await self._r.expire(_key(trace_id), self._ttl)
        except Exception:
            self._disable_writes()
            log.warning("重看缓存设置 TTL 失败 trace_id=%s", trace_id, exc_info=True)

    async def delete(self, trace_id: str) -> None:
        if not self._writes_available():
            return
        try:
            async with asyncio.timeout(_OP_TIMEOUT_SEC):
                await self._r.delete(_key(trace_id))
        except Exception:
            self._disable_writes()
            log.warning("重看缓存删除失败 trace_id=%s", trace_id, exc_info=True)

    async def exists(self, trace_id: str) -> bool:
        async with asyncio.timeout(_OP_TIMEOUT_SEC):
            return bool(await self._r.exists(_key(trace_id)))

    async def read(self, trace_id: str, after: str | None) -> list[tuple[str, str]]:
        """XRANGE 偏移回放;after 为独占起点(重看方已收到的最后 entry id)。"""
        min_id = f"({after}" if after else "-"
        async with asyncio.timeout(_OP_TIMEOUT_SEC):
            entries = cast(
                "list[tuple[str, dict[str, str]]]",
                await self._r.xrange(_key(trace_id), min=min_id, max="+", count=REPLAY_MAXLEN),
            )
        out: list[tuple[str, str]] = []
        for entry_id, fields in entries:
            payload = fields.get("f")
            if payload is not None:
                out.append((str(entry_id), str(payload)))
        return out

    async def tail(self, trace_id: str, after: str | None) -> AsyncIterator[tuple[str, str] | None]:
        """XREAD BLOCK 续读;空读且键消失=缓存过期,结束;否则以 None 报心跳。"""
        last_id = after or "0-0"
        while True:
            try:
                resp = cast(
                    "list[tuple[str, list[tuple[str, dict[str, str]]]]]",
                    await self._r.xread({_key(trace_id): last_id}, count=100, block=_BLOCK_MS),
                )
            except Exception:
                log.warning("重看续读失败 trace_id=%s", trace_id, exc_info=True)
                return
            if not resp:
                try:
                    if not await self._r.exists(_key(trace_id)):
                        return
                except Exception:  # noqa: BLE001
                    log.warning("重看续读结束:exists 异常 trace_id=%s", trace_id)
                    return
                yield None
                continue
            for entry_id, fields in resp[0][1]:
                last_id = str(entry_id)
                payload = fields.get("f")
                if payload is not None:
                    yield (str(entry_id), str(payload))


def build_replay_store(redis: Redis, ttl_sec: int) -> RedisReplayStore:
    """组合根工厂(供 dependencies/maintenance 复用同一构造)。"""
    return RedisReplayStore(redis, ttl_sec)

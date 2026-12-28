"""提供进程级 Redis 客户端单例和 FastAPI 依赖，供登录失败计数、令牌状态及联邦 state 使用。"""

from functools import lru_cache

from redis.asyncio import Redis, from_url

from kongming.config import get_settings


@lru_cache
def get_redis() -> Redis:
    # 套接字超时是防挂死底线:连接假死/协议失配时快速失败并换新连接,
    # 不至于单命令永久阻塞(全仓唯一阻塞命令是 replay 续读 XREAD BLOCK 15s,
    # 30s 读超时留一倍余量;空闲 30s 先 PING 验活,失配连接提前暴露)
    return from_url(
        get_settings().redis_url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=30,
        health_check_interval=30,
    )

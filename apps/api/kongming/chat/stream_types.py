"""出站帧的失败标记类型(独立模块避免 编码器 ↔ 消费器 循环 import)。"""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class StreamFailure:
    """传输/意外失败标记:发送端据此下发预制的 AGENT_UNAVAILABLE 错误结尾。"""

    reason_code: Literal["AGENT_UNAVAILABLE"] = "AGENT_UNAVAILABLE"

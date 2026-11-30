"""公开 SSE 帧编码(单源):直播中继与重看缓存共用同一信封形态。

帧载荷 = `{"type": "...", "data": {...}}`;直播与重放逐字同形
(query-streaming spec「事件类型与公开事件协议同形」)。
"""

import json
from typing import Literal, cast

from pydantic import TypeAdapter

from kongming.chat.finalize import AGENT_UNAVAILABLE_TEXT
from kongming.chat.results import ChatOutcome
from kongming.chat.schemas import (
    ChatStreamEvent,
    StreamErrorEvent,
    StreamErrorOut,
    StreamResultEvent,
    to_chat_query_out,
)
from kongming.chat.stream_types import StreamFailure

EVENT_ADAPTER: TypeAdapter[ChatStreamEvent] = TypeAdapter(ChatStreamEvent)


def prebuilt_error_data(reason_code: Literal["AGENT_UNAVAILABLE", "STREAM_OUTPUT_FAILED"]) -> str:
    """预制错误结尾的 data 载荷(构造期编码,发送路径上不再有可失败的编码)。"""
    out = StreamErrorOut(error=AGENT_UNAVAILABLE_TEXT, reason_code=reason_code)
    return EVENT_ADAPTER.dump_json(StreamErrorEvent(type="error", data=out)).decode()


AGENT_UNAVAILABLE_DATA = prebuilt_error_data("AGENT_UNAVAILABLE")
STREAM_OUTPUT_FAILED_DATA = prebuilt_error_data("STREAM_OUTPUT_FAILED")


def encode_outbound(item: ChatOutcome | ChatStreamEvent | StreamFailure) -> str:
    """出站元素 → 信封 data 载荷;转换或编码失败按输出失败收尾(调用方处理)。"""
    if isinstance(item, ChatOutcome):
        # 统一出口:正常/业务失败/无需 Agent/已取消的终态都与同步响应同构
        return EVENT_ADAPTER.dump_json(
            StreamResultEvent(type="result", data=to_chat_query_out(item))
        ).decode()
    if isinstance(item, StreamFailure):
        return AGENT_UNAVAILABLE_DATA
    return EVENT_ADAPTER.dump_json(item).decode()


def is_terminal_payload(payload: str) -> bool:
    """重放收束判据:result/error 为公开终态帧(其余帧继续续读)。"""
    try:
        parsed: object = json.loads(payload)
    except ValueError:
        return False
    return isinstance(parsed, dict) and cast("dict[str, object]", parsed).get("type") in (
        "result",
        "error",
    )

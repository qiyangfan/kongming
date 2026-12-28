"""记忆提取内部端点(api 回调,成功问答轮后台任务)。

原驻组合根 main.py 的领域映射段(extract-memory 端点 + 槽位收敛);
与 session_summary_api 同款按端点族拆分。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from fastapi import APIRouter
from pydantic import BaseModel, Field

from kongming_agent.graph.extract_prompt import EXTRACT_MEMORY_SYSTEM
from kongming_agent.graph.nodes import parse_summary_json
from kongming_agent.internal_callback import llm_callback

router = APIRouter(tags=["internal"])

_MEMORY_SLOTS_LIMIT = 3  # 单轮最多收敛 3 条槽位(记忆面契约)


class ExtractMemoryIn(BaseModel):
    """记忆提取请求(api 回调,成功问答轮后台任务)。"""

    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(default="", max_length=2000)  # 摘要(截断后)


class ExtractMemoryOut(BaseModel):
    # 槽位 patch 形态 [{preferred_datasource:"…"}];metric_aliases 可为数组
    memories: list[dict[str, object]] = []  # ≤3;空=无值得写入槽位


@router.post("/internal/extract-memory", response_model=ExtractMemoryOut)
async def extract_memory_endpoint(req: ExtractMemoryIn) -> ExtractMemoryOut:
    """LLM 记忆提取(隐式路径;全新撰写 prompt,非上游逐字资产);
    失败/畸形收敛空数组(api 侧静默跳过)。"""
    from kongming_agent import deps

    async def call() -> str:
        return await deps.get_llm().chat(
            EXTRACT_MEMORY_SYSTEM,
            f"用户问题:{req.question}\n助手答复:{req.answer[:1000]}\n\n输出 JSON:",
            temperature=0.1,
            max_tokens=300,
            task="EXTRACT",  # 任务路由(缺省主模型)
        )

    def on_error() -> ExtractMemoryOut:
        return ExtractMemoryOut()

    return await llm_callback(call, on_error, _memory_out(parse_summary_json))


def _memory_out(
    parse_summary_json: Callable[[str], dict[str, object]],
) -> Callable[[str], ExtractMemoryOut]:
    """extract-memory 成功映射:LLM 原始输出 → 槽位清单(过滤空槽,截取 3 条);
    畸形 JSON 由 parse_summary_json 收敛空 dict,同走空数组降级。"""

    def on_ok(raw: str) -> ExtractMemoryOut:
        parsed = parse_summary_json(raw)
        out: list[dict[str, object]] = []
        memories_raw = parsed.get("memories")
        # isinstance 收窄产物元素型仍 Unknown,守卫后 cast 再用(判定序不变)
        for item in cast("list[object]", memories_raw if isinstance(memories_raw, list) else []):
            typed = cast("dict[str, object]", item) if isinstance(item, dict) else None
            if typed is None:
                continue
            kept = {str(k): v for k, v in typed.items() if v is not None and v != "" and v != []}
            if kept:
                out.append(kept)
        return ExtractMemoryOut(memories=out[:_MEMORY_SLOTS_LIMIT])

    return on_ok

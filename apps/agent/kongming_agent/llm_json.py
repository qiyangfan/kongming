"""LLM JSON 输出的容错解析单源。

八个调用点(graph/nodes、suggester、describer、report_gen、task_gen、
collab_gen、roundtable_gen、llm_protocol)曾各自复制「剥围栏+截取括号+
json.loads」样板,失败语义分三派(返回 None/返回空 dict/抛异常)。
本模块只提供两个纯函数:strip_fence 负责剥 markdown 围栏与语言前缀,
json_object 负责对象容错解析;数组/异常派由调用方在截取后自行处理
(task_gen/collab_gen 的拓扑解析截取 [..],report_gen/suggester/describer
把解析失败翻译为各自领域异常)。"""

from __future__ import annotations

import json
from typing import cast


def strip_fence(raw: str) -> str:
    """剥 LLM 输出的 markdown 代码围栏与 ```json 语言前缀,返回净文本。"""
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if text.endswith("```"):
            text = text[:-3]
    if text.lower().startswith("json"):
        text = text[4:]
    return text


def json_object(raw: str) -> dict[str, object] | None:
    """LLM 输出 → JSON 对象(剥围栏+取首尾花括号子串;畸形/非对象返回 None)。"""
    text = strip_fence(raw)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return cast("dict[str, object]", obj) if isinstance(obj, dict) else None

"""task 域共享序列化:jsonb 参数统一的 JSON 编码。

各 SQL 仓储写 jsonb 列的编码口径单点(ensure_ascii=False 保中文原文,
default=str 兜底 datetime/UUID 等非原生类型)。
"""

import json


def dump_json(value: object) -> str:
    """对象编码为可写 jsonb 列的 JSON 字符串(仓储层共用)。"""
    return json.dumps(value, ensure_ascii=False, default=str)

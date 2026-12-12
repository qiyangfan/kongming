"""原生扩展加载与清单注入。

Python 侧仍是常量唯一定义处(liannu.rules);编译产物缺失时 ImportError
干净上抛,消费方按「引擎不可用」降级内置路径,不阻断启动。
"""

from importlib import import_module
from typing import Any

from liannu.rules import (
    FORBIDDEN_FUNCS,
    RESERVED_SCHEMA_NAMES,
    RESERVED_TABLE_NAMES,
    RESERVED_TABLE_PREFIXES,
)


def load_native() -> Any:
    """加载编译产物 liannu._native(类型检查不可达,以 Any 承载)。"""
    return import_module("liannu._native")


def parse_native(sql: str, dialect: str, max_depth: int) -> Any:
    """调用原生单遍解析;清单常量每次注入,不在 Rust 侧重复字面值。"""
    return load_native().parse_artifact(
        sql,
        dialect,
        max_depth,
        list(RESERVED_TABLE_PREFIXES),
        sorted(RESERVED_TABLE_NAMES),
        sorted(RESERVED_SCHEMA_NAMES),
        sorted(FORBIDDEN_FUNCS),
    )

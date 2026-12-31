"""澄清候选的共享净化与数量边界。"""

import unicodedata
from typing import cast

MAX_CLARIFY_OPTIONS = 4
MAX_CLARIFY_OPTION_LENGTH = 240
_MAX_CLARIFY_OPTION_SCAN = 16


def sanitize_clarify_options(raw: object) -> list[str]:
    """清理澄清候选文本，并在数量或单条长度越界时丢弃异常项。"""
    if not isinstance(raw, list):
        return []
    options: list[str] = []
    for item in cast("list[object]", raw[:_MAX_CLARIFY_OPTION_SCAN]):
        if not isinstance(item, str):
            continue
        cleaned: list[str] = []
        for character in item:
            if unicodedata.category(character) == "Cc":
                cleaned.append(" ")
                continue
            cleaned.append(character)
        option = " ".join("".join(cleaned).split())
        if not option or len(option) > MAX_CLARIFY_OPTION_LENGTH or option in options:
            continue
        options.append(option)
        if len(options) == MAX_CLARIFY_OPTIONS:
            break
    return options if len(options) >= 2 else []

"""OIDC state cookie 编解码和回调校验。"""

import hashlib
import secrets
import time
from collections.abc import Mapping

STATE_COOKIE_MAX = 8
_STATE_COOKIE_NAME_HEX_LENGTH = 64


def decode_states(raw: str | None) -> list[str]:
    """把兼容单值格式的 cookie 解成 state 列表。"""
    if not raw:
        return []
    return [state for state in raw.split(".") if state]


def encode_states(states: list[str]) -> str:
    """去重保序并限制 cookie 中保留的并发登录数。"""
    unique = list(dict.fromkeys(state for state in states if state))
    return ".".join(unique[-STATE_COOKIE_MAX:])


def remove_state(states: list[str], target: str) -> list[str] | None:
    """常量时间比对回调 state;匹配时返回移除后的列表,否则返回 None。"""
    target_bytes = target.encode("utf-8", "surrogatepass")
    remaining: list[str] = []
    matched = False
    for state in states:
        equal = secrets.compare_digest(state.encode(), target_bytes)
        matched = matched or equal
        if not equal:
            remaining.append(state)
    return remaining if matched else None


def state_cookie_name(cookie_prefix: str, state: str) -> str:
    """为每个待完成登录生成独立 cookie 名,避免并发回调互相覆盖。"""
    digest = hashlib.sha256(state.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{cookie_prefix}_{digest}"


def new_state_cookie_value(state: str) -> str:
    """记录 state 与创建顺序,供回调校验和上限淘汰使用。"""
    return f"{time.time_ns()}.{state}"


def has_state_cookie(cookies: Mapping[str, str], cookie_prefix: str, state: str) -> bool:
    """常量时间校验 state 对应的独立浏览器 cookie。"""
    value = cookies.get(state_cookie_name(cookie_prefix, state))
    if value is None:
        return False
    _, separator, stored_state = value.partition(".")
    return bool(separator) and secrets.compare_digest(
        stored_state.encode("utf-8", "surrogatepass"), state.encode("utf-8", "surrogatepass")
    )


def state_cookie_names(cookies: Mapping[str, str], cookie_prefix: str) -> list[str]:
    """列出指定登录面的独立 state cookie,排除旧版聚合 cookie。"""
    prefix = f"{cookie_prefix}_"
    return [
        name
        for name in cookies
        if name.startswith(prefix)
        and len(name.removeprefix(prefix)) == _STATE_COOKIE_NAME_HEX_LENGTH
        and all(character in "0123456789abcdef" for character in name.removeprefix(prefix))
    ]


def oldest_state_cookie_name(cookies: Mapping[str, str], cookie_prefix: str) -> str | None:
    """找到最早创建的 state cookie,维持同一登录面的数量上限。"""
    names = state_cookie_names(cookies, cookie_prefix)
    if not names:
        return None

    def issued_at(name: str) -> int:
        value = cookies.get(name, "")
        timestamp, separator, _ = value.partition(".")
        if not separator:
            return 0
        try:
            return int(timestamp)
        except ValueError:
            return 0

    return min(names, key=issued_at)

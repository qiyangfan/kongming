"""页级解析路由(auto/visual)纯函数:数字文本页零视觉调用。

路由只读文本层事实,不依赖文件名/租户/文档内容语义;视觉页由后续
vision 端点在页图上抽取,本函数不发起任何外呼。
"""

from dataclasses import dataclass
from typing import Literal

PageRouteKind = Literal["text", "vision", "blank"]
PAGE_PROFILES = frozenset({"auto", "visual"})


@dataclass(frozen=True)
class PageRoute:
    """单页路由结论(可观测计数与原因;调用方按 route 分派)。"""

    route: PageRouteKind
    reason: str
    text_chars: int
    quality_ok: bool


def route_page(
    text: str,
    *,
    profile: str,
    min_chars: int = 20,
    empty_text_route: Literal["blank", "vision"] = "blank",
) -> PageRoute:
    """按解析档与文本层质量选择 text/vision/blank。

    auto:空白页跳过;文本长度 ≥min_chars 且无替换符/控制字符走 text,
    否则 vision。visual:空白页跳过,其余整页走 vision(数字表格/多栏的
    显式高保真档)。profile 非法显式失败,不静默回落。
    """
    if profile not in PAGE_PROFILES:
        raise ValueError(f"parse_profile 非法: {profile}")
    stripped = text.strip()
    if not stripped:
        if empty_text_route == "vision":
            return PageRoute(
                route="vision",
                reason="text_layer_missing",
                text_chars=0,
                quality_ok=True,
            )
        return PageRoute(route="blank", reason="blank_page", text_chars=0, quality_ok=True)
    chars = len(stripped)
    replacement = text.count("\ufffd")
    controls = sum(1 for ch in text if ord(ch) < 32 and ch not in "\n\r\t")
    quality_ok = replacement == 0 and controls == 0
    if profile == "visual":
        return PageRoute(
            route="vision",
            reason="visual_profile",
            text_chars=chars,
            quality_ok=quality_ok,
        )
    if not quality_ok:
        return PageRoute(
            route="vision",
            reason="text_quality_low",
            text_chars=chars,
            quality_ok=False,
        )
    if chars < min_chars:
        return PageRoute(
            route="vision",
            reason="text_too_short",
            text_chars=chars,
            quality_ok=True,
        )
    return PageRoute(route="text", reason="text_layer_ok", text_chars=chars, quality_ok=True)

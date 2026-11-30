"""页级解析路由:auto/visual/空白/低质量文本。"""

import pytest

from kongming.rag.page_routing import route_page


def test_auto_text_page_skips_vision() -> None:
    r = route_page("这是足够长的数字文本页面内容,无需视觉。", profile="auto")
    assert r.route == "text" and r.reason == "text_layer_ok" and r.quality_ok


def test_auto_short_page_goes_vision() -> None:
    r = route_page("短", profile="auto")
    assert r.route == "vision" and r.reason == "text_too_short"


def test_auto_low_quality_page_goes_vision() -> None:
    r = route_page("足够长的文本" * 10 + "\ufffd", profile="auto")
    assert r.route == "vision" and r.reason == "text_quality_low"


def test_blank_page_never_calls_vision() -> None:
    assert route_page(" \n\t ", profile="auto").route == "blank"
    assert route_page("", profile="visual").route == "blank"


def test_pdf_missing_text_layer_goes_vision() -> None:
    r = route_page("", profile="auto", empty_text_route="vision")
    assert r.route == "vision" and r.reason == "text_layer_missing"


def test_visual_profile_forces_vision_except_blank() -> None:
    r = route_page("这是数字 PDF 的表格页,文本层存在。", profile="visual")
    assert r.route == "vision" and r.reason == "visual_profile"


def test_invalid_profile_rejected() -> None:
    with pytest.raises(ValueError):
        route_page("text", profile="fast")

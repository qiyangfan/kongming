"""扫描件 PDF OCR 回退:页序、总预算、依赖缺失与真实工具链边界。"""

# pyright: reportPrivateUsage=false

import io
import shutil
import subprocess
from pathlib import Path

import pytest
from pypdf import PdfWriter

from kongming.config import Settings
from kongming.rag.docparse import (
    _ocr_pdf,
    _page_sort_key,
    _parse_pdf,
)
from kongming.rag.models import UnsupportedFileType

_FIXTURE = Path(__file__).with_name("fixtures") / "scan_ascii.pdf"


def _blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=100)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _ocr_settings(
    *,
    langs: str = "eng",
    timeout: float = 30.0,
    max_pages: int = 20,
    min_chars: int = 1,
) -> Settings:
    return Settings(
        doc_ocr_enabled=True,
        doc_ocr_langs=langs,
        doc_ocr_timeout_sec=timeout,
        doc_ocr_max_pages=max_pages,
        doc_ocr_min_chars=min_chars,
    )


def test_page_sort_key_orders_page_numbers_numerically() -> None:
    names = [Path(f"page-{n}.png") for n in (1, 2, 9, 10, 11)]
    shuffled = [Path(f"page-{n}.png") for n in (10, 1, 11, 2, 9)]
    assert sorted(shuffled, key=_page_sort_key) == names


def test_ocr_rejects_page_limit_before_invoking_tools() -> None:
    with pytest.raises(UnsupportedFileType, match="超过 OCR 上限"):
        _ocr_pdf(b"", page_count=2, settings=_ocr_settings(max_pages=1))


def test_ocr_rejects_missing_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kongming.rag.docparse.shutil.which", _no_tool)
    with pytest.raises(UnsupportedFileType, match="缺少 pdftoppm"):
        _ocr_pdf(b"", page_count=1, settings=_ocr_settings())


def test_ocr_rejects_empty_recognition(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kongming.rag.docparse.shutil.which", _true_tool)
    monkeypatch.setattr("kongming.rag.docparse._render_pdf_images", _fake_render)
    monkeypatch.setattr("kongming.rag.docparse._ocr_images", _empty_ocr)
    with pytest.raises(UnsupportedFileType, match="未识别出文本"):
        _ocr_pdf(b"x", page_count=1, settings=_ocr_settings())


def test_ocr_maps_render_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kongming.rag.docparse.shutil.which", _true_tool)

    def _timeout(*_args: object, **_kwargs: object) -> list[Path]:
        raise subprocess.TimeoutExpired("pdftoppm", 1)

    monkeypatch.setattr("kongming.rag.docparse._render_pdf_images", _timeout)
    with pytest.raises(UnsupportedFileType, match="OCR 超时"):
        _ocr_pdf(b"x", page_count=1, settings=_ocr_settings())


def test_pdf_without_text_layer_falls_back_to_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kongming.rag.docparse.get_settings", lambda: _ocr_settings(min_chars=20))
    monkeypatch.setattr("kongming.rag.docparse._ocr_pdf", _fake_ocr_pdf)
    assert _parse_pdf(_blank_pdf()) == "OCR TEXT"


@pytest.mark.skipif(
    shutil.which("pdftoppm") is None or shutil.which("tesseract") is None,
    reason="本机缺少 pdftoppm/tesseract",
)
def test_real_scanned_pdf_ocr_fixture() -> None:
    text = _ocr_pdf(
        _FIXTURE.read_bytes(),
        page_count=1,
        settings=_ocr_settings(langs="eng", timeout=60),
    )
    assert "DEVICE" in text.upper()
    assert "PDF-2026" in text


def _no_tool(_name: str) -> str | None:
    return None


def _true_tool(_name: str) -> str:
    return "/bin/true"


def _fake_render(*_args: object, **_kwargs: object) -> list[Path]:
    return [Path("page-1.png")]


def _empty_ocr(*_args: object, **_kwargs: object) -> str:
    return ""


def _fake_ocr_pdf(*_args: object, **_kwargs: object) -> str:
    return "OCR TEXT"

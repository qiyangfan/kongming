"""PDF/DOCX 解析边界:表格单元格必须进入纯文本,否则上传成功但事实不可检索。"""

import io

import docx
import pytest
from pypdf import PdfWriter

from kongming.rag.docparse import _normalize_pdf_text, parse_to_text  # pyright: ignore[reportPrivateUsage]
from kongming.rag.models import UnsupportedFileType


def _docx_with_table() -> bytes:
    document = docx.Document()
    document.add_paragraph("设备租赁价目")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "型号"
    table.cell(0, 1).text = "押金"
    table.cell(1, 0).text = "云杉 X7 Pro"
    table.cell(1, 1).text = "800 元"
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def test_docx_table_cells_are_extracted() -> None:
    text = parse_to_text(_docx_with_table(), "设备价目.docx")
    assert "设备租赁价目" in text
    assert "云杉 X7 Pro" in text
    assert "800 元" in text


def test_docx_empty_after_parse_rejected() -> None:
    import pytest

    from kongming.rag.models import UnsupportedFileType

    document = docx.Document()
    buf = io.BytesIO()
    document.save(buf)
    with pytest.raises(UnsupportedFileType):
        parse_to_text(buf.getvalue(), "空.docx")


def test_pdf_without_text_layer_points_to_async_import() -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=100)
    buf = io.BytesIO()
    writer.write(buf)
    with pytest.raises(UnsupportedFileType, match="异步导入"):
        parse_to_text(buf.getvalue(), "scan.pdf")


def test_pdf_text_normalizes_cjk_compatibility_and_spaces() -> None:
    text = _normalize_pdf_text("设备⽀持码：CN-PDF-2026   押⾦：800 元")
    assert "设备支持码" in text
    assert "押金" in text
    assert "   " not in text

"""将 PDF 和 DOCX 解析为纯文本，供 Markdown 分块器处理；不支持旧版 DOC。
解析是同步 CPU 操作，调用方应在线程中执行。"""

import io
import logging
import re
import unicodedata

from kongming.rag.models import UnsupportedFileType

log = logging.getLogger(__name__)

TEXT_EXTENSIONS = frozenset({".md", ".markdown", ".txt"})
BINARY_EXTENSIONS = frozenset({".pdf", ".docx"})


def supported_extension(name: str) -> str | None:
    """文件名 → 小写扩展名;不支持的扩展名返回 None(端点 400)。"""
    lower = name.lower()
    for ext in TEXT_EXTENSIONS | BINARY_EXTENSIONS:
        if lower.endswith(ext):
            return ext
    return None


def parse_to_text(content: bytes, filename: str) -> str:
    """文件字节 → 纯文本(在工作线程内调用;解析失败/空文本抛 UnsupportedFileType)。

    解析失败与「内容为空」同口径 400:两者都无法产出可用表块,不写入知识库。
    """
    lower = filename.lower()
    if lower.endswith(".pdf"):
        text = _parse_pdf(content)
    elif lower.endswith(".docx"):
        text = _parse_docx(content)
    else:
        # 文本类(md/markdown/txt):utf-8 解码失败按解析失败处理
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as e:
            raise UnsupportedFileType("文本文件解码失败(须为 UTF-8)") from e
    if not text.strip():
        raise UnsupportedFileType("文件解析后无文本内容(扫描件/空文档?)")
    return text


def _parse_pdf(content: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as e:  # pragma: no cover - 依赖缺失属部署错误
        raise UnsupportedFileType("pypdf 未安装") from e
    try:
        reader = PdfReader(io.BytesIO(content))
        pages = [page.extract_text() or "" for page in reader.pages]
    except Exception as e:  # pypdf 异常族宽:加密/损坏/畸形结构统一 400
        log.info("PDF 解析失败: %s", e)
        raise UnsupportedFileType(f"PDF 解析失败:{e.__class__.__name__}") from e
    text = _normalize_pdf_text("\n".join(pages))
    if not text.strip():
        raise UnsupportedFileType("PDF 无可提取文本层,请使用异步导入(扫描件)")
    return text


def _normalize_pdf_text(text: str) -> str:
    """PDF 提取文本归一:兼容汉字统一 + 压缩制表/多空格与多余空行。"""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]{2,}", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def _parse_docx(content: bytes) -> str:
    try:
        import docx
    except ImportError as e:  # pragma: no cover - 依赖缺失属部署错误
        raise UnsupportedFileType("python-docx 未安装") from e
    try:
        document = docx.Document(io.BytesIO(content))
        paragraphs = [p.text for p in document.paragraphs if p.text.strip()]
        # python-docx 的 paragraphs 不含表格单元格;价目/规格常只在表格里,
        # 丢弃会让 DOCX 文档上传成功但关键事实不可检索。按行用 | 拼接保留。
        for table in document.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells]
                if any(cells):
                    paragraphs.append(" | ".join(cells))
    except Exception as e:
        log.info("docx 解析失败: %s", e)
        raise UnsupportedFileType(f"docx 解析失败:{e.__class__.__name__}") from e
    return "\n".join(paragraphs)

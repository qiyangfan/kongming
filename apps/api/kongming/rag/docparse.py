"""将 PDF 和 DOCX 解析为纯文本，供 Markdown 分块器处理；不支持旧版 DOC。
解析是同步 CPU 操作，调用方应在线程中执行。"""

import io
import logging
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from pathlib import Path

from kongming.config import Settings, get_settings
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
    settings = get_settings()
    if text.strip() and len(text.strip()) >= settings.doc_ocr_min_chars:
        return text
    if not settings.doc_ocr_enabled:
        return text
    log.info("PDF 无可用文本层,尝试 OCR:pages=%s", len(pages))
    return _ocr_pdf(content, page_count=len(pages), settings=settings)


def _page_sort_key(path: Path) -> int:
    """按 pdftoppm 输出的页码数字排序,避免 page-10 排在 page-2 前。"""
    match = re.search(r"page-(\d+)\.png$", path.name)
    return int(match.group(1)) if match else 0


def _remaining(deadline: float) -> float:
    """返回 OCR 总预算剩余秒数;耗尽时按超时失败。"""
    left = deadline - time.monotonic()
    if left <= 0:
        raise UnsupportedFileType("扫描件 OCR 超时")
    return left


def _normalize_pdf_text(text: str) -> str:
    """PDF 提取文本归一:兼容汉字统一 + 压缩制表/多空格与多余空行。"""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]{2,}", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def _render_pdf_images(
    pdf_path: Path,
    prefix: Path,
    *,
    page_count: int,
    dpi: int,
    deadline: float,
    pdftoppm: str,
) -> list[Path]:
    """渲染扫描页为 PNG;输出文件按页码数值排序后返回。"""
    subprocess.run(  # noqa: S603  # 参数为固定 list,无 shell
        [
            pdftoppm,
            "-png",
            "-r",
            str(dpi),
            "-f",
            "1",
            "-l",
            str(page_count),
            str(pdf_path),
            str(prefix),
        ],
        check=True,
        capture_output=True,
        timeout=_remaining(deadline),
    )
    return sorted(Path(pdf_path.parent).glob("page-*.png"), key=_page_sort_key)


def _ocr_images(images: list[Path], *, tesseract: str, langs: str, deadline: float) -> str:
    """逐页 tesseract OCR;返回按页顺序拼接文本。"""
    chunks: list[str] = []
    for image in images:
        proc = subprocess.run(  # noqa: S603  # 参数为固定 list,无 shell
            [tesseract, str(image), "stdout", "-l", langs],
            check=True,
            capture_output=True,
            text=True,
            timeout=_remaining(deadline),
        )
        if proc.stdout.strip():
            chunks.append(proc.stdout.strip())
    return "\n".join(chunks)


def _ocr_pdf(content: bytes, *, page_count: int, settings: Settings) -> str:
    """PDF 无文本层时逐页渲染+OCR;工具缺失/超页/超时/空结果显式失败。"""
    if page_count > settings.doc_ocr_max_pages:
        raise UnsupportedFileType(
            f"扫描件页数 {page_count} 超过 OCR 上限 {settings.doc_ocr_max_pages}"
        )
    pdftoppm = shutil.which("pdftoppm")
    tesseract = shutil.which("tesseract")
    if pdftoppm is None or tesseract is None:
        missing = "pdftoppm" if pdftoppm is None else "tesseract"
        raise UnsupportedFileType(f"扫描件 OCR 缺少 {missing}(请安装 poppler/tesseract)")
    deadline = time.monotonic() + settings.doc_ocr_timeout_sec
    langs = settings.doc_ocr_langs
    dpi = settings.doc_ocr_dpi
    try:
        with tempfile.TemporaryDirectory(prefix="km-ocr-") as tmp:
            pdf_path = Path(tmp) / "input.pdf"
            pdf_path.write_bytes(content)
            prefix = Path(tmp) / "page"
            images = _render_pdf_images(
                pdf_path,
                prefix,
                page_count=page_count,
                dpi=dpi,
                deadline=deadline,
                pdftoppm=pdftoppm,
            )
            if not images:
                raise UnsupportedFileType("扫描件 OCR 未生成页面图像")  # noqa: TRY301
            text = _normalize_pdf_text(
                _ocr_images(images, tesseract=tesseract, langs=langs, deadline=deadline)
            )
            if not text.strip():
                raise UnsupportedFileType("扫描件 OCR 未识别出文本")  # noqa: TRY301
            return text
    except UnsupportedFileType:
        raise
    except subprocess.TimeoutExpired as e:
        raise UnsupportedFileType("扫描件 OCR 超时") from e
    except (subprocess.CalledProcessError, OSError) as e:
        log.info("扫描件 OCR 失败: %s", e)
        raise UnsupportedFileType(f"扫描件 OCR 失败:{e.__class__.__name__}") from e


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

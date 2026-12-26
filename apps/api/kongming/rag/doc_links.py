"""文档链接结构:从父块正文提取跨文档链接,生成稳定目标键。"""

import re
import unicodedata

_LINK = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)")
_EXTENSION = re.compile(r"\.(?:md|markdown|pdf|docx?|txt|html?|rst)$")
# 代词开头子句:多跳/链式问句的「承接指代」信号,召回与链接两处共用
LEADING_PRONOUN_RE = re.compile(r"^(它|他|她|它们|他们|她们|这|那|该|此)")


def normalize_link_key(value: str) -> str:
    """链接标题/URL slug → 匹配键:小写、去文档扩展名与标点、英文复数尾 s。

    只去掉文档扩展名,不把「1.28」一类版本后缀当扩展名截掉,否则同名文档
    与链接标题会落到不同的键上。"""
    text = unicodedata.normalize("NFKC", value).strip().lower()
    text = _EXTENSION.sub("", text)
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text)
    if len(text) > 4 and text.isascii() and text.endswith("s"):
        text = text[:-1]
    return text[:512]


def normalize_match_text(value: str) -> str:
    """正文提及匹配键:大小写/标点/空白归一,不截断长正文。

    normalize_link_key 面向标题/URL,会截到 512 字符;父块正文可能更长,
    标题提及检测必须用不截断的版本,否则后半段标题会被静默漏掉。"""
    text = unicodedata.normalize("NFKC", value).strip().lower()
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text)


def extract_document_links(text: str) -> list[dict[str, str]]:
    """父块正文中的 Markdown 链接 → 去重目标行(标题/URL/key)。

    锚点链接和空目标跳过;同一父块同一 target_key 只保留首次出现。
    标题优先,URL 最后一段兜底,供入库时与文档名做通用匹配。
    """
    out: dict[str, dict[str, str]] = {}
    for match in _LINK.finditer(text):
        title = match.group(1).strip()
        url = match.group(2).strip()
        if not url or url.startswith("#"):
            continue
        # 带 scheme 的是站外链接:末段 slug 不能当文档键,否则会误桥接到同名本地文档
        if re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I):
            continue
        path = url.split("#", 1)[0].split("?", 1)[0].rstrip("/")
        slug = path.rsplit("/", 1)[-1] if path else ""
        key = normalize_link_key(slug) or normalize_link_key(title)
        if not key:
            continue
        out.setdefault(
            key,
            {
                "target_title": title[:256],
                "target_url": url,
                "target_key": key,
            },
        )
    return list(out.values())

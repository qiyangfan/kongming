"""净化文档问答中的引用键。只保留命中来源列表的合法键；可读前缀变化时按哈希后缀归一，文档名/章节标题别名归一到对应父块键。无匹配项时移除引用标记但保留其中的文字，并返回剥离数量。"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# 引用标记:【…】全角方括号(与 DOC_ANSWER_SYSTEM 纪律段标注形态一致)
_MARK_RE = re.compile("【([^【】]*)】")
# 键后缀:4 位大写十六进制(derive_citation_key 定长哈希同宽)
_SUFFIX_RE = re.compile("^[0-9A-F]{4}$")


@dataclass(frozen=True)
class SanitizeResult:
    """净化产物:正文(降级后)+ 被剥离标记数 + 存活键集合(按出现序去重)。"""

    text: str
    stripped: int = 0
    surviving_keys: tuple[str, ...] = field(default_factory=tuple[str, ...])


def is_citation_key_shape(token: str) -> bool:
    """键形态判定(纯函数):`前缀-后缀` 且末段为 4 位大写十六进制。

    普通中括号文本(无 `-`+哈希末段)不属键形态——净化不得误伤非标记内容。
    """
    if "-" not in token:
        return False
    head, _, tail = token.rpartition("-")
    return not (not head or not _SUFFIX_RE.match(tail))


def _suffix_of(key: str) -> str:
    return key.rpartition("-")[2]


def _clean_title(value: str) -> str:
    """文档名/章节名归一:去 Markdown 标题符、前导序号和首尾空白。"""
    text = re.sub(r"^[#\s]+", "", str(value or ""))
    text = re.sub(r"^\d+[.、\s]*", "", text)
    return text.strip()


def _doc_title(doc_name: str) -> str:
    """文档名去掉末尾扩展名;与 derive_citation_key 的可读前缀同口径。"""
    return re.sub(r"\.[^.]+$", "", doc_name).strip()


def build_citation_aliases(doc_hints: Iterable[Mapping[str, object]]) -> dict[str, str]:
    """父块命中集 → 文档名/章节标题别名表;只收标题形态,不做模糊匹配。

    同名标题出现在多个父块时不建别名:猜不准来源时宁可不归一,避免把引用
    标到错误文档。"""
    candidates: dict[str, set[str]] = {}
    for hit in doc_hints:
        key = str(hit.get("citation_key") or "")
        if not key:
            continue
        source_ref = str(hit.get("source_ref") or "")
        doc_name, _, section = source_ref.partition(" §")
        names = [doc_name, _doc_title(doc_name), section]
        content = str(hit.get("content") or "")
        first_line = content.splitlines()[0] if content else ""
        if first_line.lstrip().startswith("#"):
            names.append(first_line)
        for raw in names:
            name = _clean_title(raw)
            if name:
                candidates.setdefault(name, set()).add(key)
    return {name: next(iter(keys)) for name, keys in candidates.items() if len(keys) == 1}


def _canonical_key(
    token: str,
    legal: set[str],
    by_suffix: dict[str, str],
    aliases: Mapping[str, str],
) -> str | None:
    """合法键归一:全等优先;裸后缀/键形态按唯一后缀匹配;标题别名再兜底。"""
    if token in legal:
        return token
    if _SUFFIX_RE.fullmatch(token):
        return by_suffix.get(token)
    if is_citation_key_shape(token):
        return by_suffix.get(_suffix_of(token))
    for candidate in (token, _clean_title(token)):
        if candidate in legal:
            return candidate
        alias = aliases.get(candidate)
        if alias is not None and alias in legal:
            return alias
    return None


def sanitize_citations(
    text: str,
    legal_keys: list[str] | tuple[str, ...],
    alias_keys: Mapping[str, str] | None = None,
) -> SanitizeResult:
    """两级匹配净化(纯函数)。

    - 全等于合法键 → 原样保留;
    - 末段哈希后缀全等于某合法键后缀(模型改写人读前缀)→ **归一为该
      合法键**(权威形态;chat spec:正文与 sources 双向无幽灵);
    - 文档名/章节标题别名命中 → 归一为对应父块键;
    - 皆不命中 → 降级为纯文本(剥掉【】、保留括号内文字);
    - legal_keys 为空(闲聊/未覆盖/降级路径)→ 整体原样返回(零标记误伤)。
    """
    if not legal_keys or not text:
        return SanitizeResult(text=text, stripped=0, surviving_keys=())
    legal = set(legal_keys)
    by_suffix = {_suffix_of(k): k for k in legal_keys}
    aliases = alias_keys or {}
    stripped = 0
    surviving: list[str] = []

    def _replace(m: re.Match[str]) -> str:
        nonlocal stripped
        token = m.group(1).strip()
        canonical = _canonical_key(token, legal, by_suffix, aliases)
        if canonical is not None:
            if canonical not in surviving:
                surviving.append(canonical)
            return m.group(0) if canonical == token else f"【{canonical}】"
        if is_citation_key_shape(token):
            stripped += 1
            return token
        # 非键形态的中括号文本(普通内容):原样保留,不误伤
        return m.group(0)

    return SanitizeResult(
        text=_MARK_RE.sub(_replace, text),
        stripped=stripped,
        surviving_keys=tuple(surviving),
    )


def surviving_markers(text: str) -> list[str]:
    """正文中的存活标记(按出现序去重)——sources 投影的输入(纯函数)。"""
    out: list[str] = []
    for m in _MARK_RE.finditer(text):
        token = m.group(1).strip()
        if token not in out:
            out.append(token)
    return out

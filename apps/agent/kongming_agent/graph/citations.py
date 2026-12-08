"""净化文档问答中的引用键。只保留命中来源列表的合法键；可读前缀变化时按哈希后缀归一，文档名/章节标题别名归一到对应父块键。无匹配项时移除引用标记但保留其中的文字，并返回剥离数量；负向断言句内的合法引用同样剥离（无支撑句不标来源）。"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from kongming_agent.graph.doc_subject import split_source_ref

# 引用标记:【…】全角方括号(与 DOC_ANSWER_SYSTEM 纪律段标注形态一致)
_MARK_RE = re.compile("【([^【】]*)】")
# 键后缀:大写十六进制哈希(derive_citation_key 现为 8 位;历史 4 位键仍需识别,
# 故形态判定放宽到 4–8 位,后缀匹配仍按全等,不会误配)
_SUFFIX_RE = re.compile("^[0-9A-F]{4,8}$")
# 负向断言:引用只标注支撑内容,「文档未提及」不是证据
# 元断言:「文档没写」这类无支撑断言,标来源与句意矛盾,无条件剥离
_NEGATIVE_MARKERS = (
    "未提及",
    "未提到",
    "没有提及",
    "没有提到",
    "未说明",
    "无法回答",
)
# 内容级缺失词:「未包含在保修范围内」「无法确认供应商资质」是文档写明的事实
# (有据可引),只有主语是文档/资料本身(「文档未包含 X」)才按无支撑断言处理
_CONTENT_NEGATIVE = ("未涉及", "未包含", "未覆盖", "未记载", "未找到", "未出现", "无法确认")
_DOC_SUBJECT = re.compile(r"(?:文档|资料|材料|报告|原文|文中|图中|表中|文件|手册|合同|条款)")
# 别名最短长度:过短的名字(单字母/两字泛称)会吞掉普通方括号文本
_MIN_ALIAS_LEN = 3
# 分句单位:句读连同其后紧跟的引用标记一并归入前一分句——句末标注随句判定负向,
# 无需挪动标记位置(挪位会改写不含负向词的正文标点,连非引用括号也一起挪)
_CLAUSE_RE = re.compile(r"[^。！？；;!?，,\n]*[。！？；;!?，,\n]?(?:【[^【】]*】)*")


@dataclass(frozen=True)
class SanitizeResult:
    """净化产物:正文(降级后)+ 被剥离标记数 + 存活键集合(按出现序去重)。"""

    text: str
    stripped: int = 0
    surviving_keys: tuple[str, ...] = field(default_factory=tuple[str, ...])


def is_citation_key_shape(token: str) -> bool:
    """键形态判定(纯函数):`前缀-后缀` 且末段为 4–8 位大写十六进制。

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


def _hit_alias_candidates(hit: Mapping[str, object]) -> tuple[list[str], list[str], str]:
    """单条命中 → (文档级别名候选, 章节级别名候选, 归属文档名)。

    归属用原始文档名:清洗会剥掉前导数字,直接用清洗后的名字会把不同年份的
    同名文档并成一家。"""
    source_ref = str(hit.get("source_ref") or "")
    doc_name, section = split_source_ref(source_ref)
    doc_aliases = [
        alias
        for alias in (_clean_title(doc_name), _clean_title(_doc_title(doc_name)))
        if len(alias) >= _MIN_ALIAS_LEN
    ]
    names = [section]
    content = str(hit.get("content") or "")
    first_line = content.splitlines()[0] if content else ""
    if first_line.lstrip().startswith("#"):
        names.append(first_line)
    section_aliases = [
        name for name in (_clean_title(raw) for raw in names) if len(name) >= _MIN_ALIAS_LEN
    ]
    return doc_aliases, section_aliases, doc_name.strip()


def build_citation_aliases(doc_hints: Iterable[Mapping[str, object]]) -> dict[str, str]:
    """父块命中集 → 文档名/章节标题别名表;只收标题形态,不做模糊匹配。

    同名标题出现在多个父块时不建别名:猜不准来源时宁可不归一,避免把引用
    标到错误文档。"""
    candidates: dict[str, set[str]] = {}
    owners: dict[str, set[str]] = {}
    doc_first: dict[str, str] = {}
    for hit in doc_hints:
        key = str(hit.get("citation_key") or "")
        if not key:
            continue
        doc_aliases, section_aliases, owner = _hit_alias_candidates(hit)
        # 文档级别名允许多父块(同一文档内取首个命中键),跨文档同名则不建别名
        for doc_alias in doc_aliases:
            doc_first.setdefault(doc_alias, key)
            owners.setdefault(doc_alias, set()).add(owner)
        for name in section_aliases:
            candidates.setdefault(name, set()).add(key)
            owners.setdefault(name, set()).add(owner)
    aliases: dict[str, str] = {}
    for name, keys in candidates.items():
        # 章节名:命中键唯一,且不与别的文档撞名
        if len(keys) == 1 and len(owners.get(name, set())) == 1:
            aliases[name] = next(iter(keys))
    for name, key in doc_first.items():
        # 文档名:同一文档多父块取首键;跨文档同名(或与章节名撞名)一律不建
        if len(owners.get(name, set())) == 1:
            aliases.setdefault(name, key)
    return aliases


def _doc_alias_key(token: str, aliases: Mapping[str, str], legal: set[str]) -> str | None:
    """把「文档名 — 标题」「文档名.md §段落」等引用写法归一到文档键。"""
    for sep in (" — ", " – ", " §", " - "):
        if sep in token:
            head = _clean_title(token.split(sep, 1)[0])
            alias = aliases.get(head)
            if alias is not None and alias in legal:
                return alias
    # 兜底:引用键里夹带文档编号(含数字的长别名)时按最长匹配归一。
    # 别名后必须是分隔符或结尾:否则「Q3报告补充说明」会被前缀命中归到「Q3报告」,
    # 把引用标到错误文档
    for name in sorted(aliases, key=len, reverse=True):
        if (
            len(name) >= 6
            and any(ch.isdigit() for ch in name)
            and re.search(rf"(?:^|[\s—–§\-]){re.escape(name)}(?=$|[\s—–§\-./])", token)
        ):
            alias = aliases[name]
            if alias in legal:
                return alias
    return None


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
        # 短名不参与别名归一:避免把普通方括号文本(选项标号、泛称)改写成引用
        if len(candidate) < _MIN_ALIAS_LEN:
            continue
        alias = aliases.get(candidate)
        if alias is not None and alias in legal:
            return alias
    return _doc_alias_key(token, aliases, legal)


def _known_prefixes(legal_keys: Iterable[str], aliases: Mapping[str, str]) -> set[str]:
    """本轮命中集里出现过的引用键前缀与文档名/章节别名(业务编号判定的已知前缀)。"""
    prefixes: set[str] = set()
    for key in legal_keys:
        head, sep, _tail = str(key).rpartition("-")
        if sep and head:
            prefixes.add(head)
            prefixes.add(_clean_title(head))
    for name in aliases:
        prefixes.add(name)
        prefixes.add(_clean_title(name))
    return prefixes


def _is_business_id(token: str, known_prefixes: set[str]) -> bool:
    """键形态但尾段全为数字、且前缀不属于任何已知文档名/别名:业务编号或日期。

    引用键后缀是哈希,约 2.3% 的合法键尾段恰好全为数字,这类键靠前缀识别——
    前缀取自本轮命中集,模型用文档名编造的数字键仍按非法键降级;真实业务编号
    (如【ORD-20260101】)原样保留,不误伤括号。
    """
    head, sep, tail = token.rpartition("-")
    if not sep or not _SUFFIX_RE.fullmatch(tail) or not tail.isdigit():
        return False
    return head not in known_prefixes and _clean_title(head) not in known_prefixes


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
    - 皆不命中 → 降级为纯文本(剥掉【】、保留括号内文字);全数字尾段且前缀
      不是已知文档名的业务编号原样保留(不误伤真实编号);
    - legal_keys 为空(闲聊/未覆盖/降级路径)→ 整体原样返回(零标记误伤)。
    """
    if not legal_keys or not text:
        return SanitizeResult(text=text, stripped=0, surviving_keys=())
    legal = set(legal_keys)
    by_suffix = {_suffix_of(k): k for k in legal_keys}
    aliases = alias_keys or {}
    known_prefixes = _known_prefixes(legal_keys, aliases)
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
        if is_citation_key_shape(token) and not _is_business_id(token, known_prefixes):
            stripped += 1
            return token
        # 非键形态的中括号文本(普通内容)与业务编号:原样保留,不误伤
        return m.group(0)

    return SanitizeResult(
        text=_MARK_RE.sub(_replace, text),
        stripped=stripped,
        surviving_keys=tuple(surviving),
    )


def strip_all_citations(text: str, keys: Iterable[str]) -> tuple[str, int]:
    """删除正文中的全部合法键标记(极性问题未覆盖时使用),返回(正文, 删除数)。"""
    legal = {key for key in keys if key}
    if not text or not legal:
        return text, 0
    dropped = 0

    def _drop(mark: re.Match[str]) -> str:
        nonlocal dropped
        if mark.group(1).strip() in legal:
            dropped += 1
            return ""
        return mark.group(0)

    return _MARK_RE.sub(_drop, text), dropped


def strip_negative_citations(text: str, keys: Iterable[str]) -> tuple[str, int]:
    """删除负向断言分句内的引用标记,返回(正文, 删除数)。

    引用标记表达「此处有文档支撑」;「文档未提及」是无支撑断言,标注来源
    会与句意矛盾。按句读切分句(句末标注并入前一分句),只对含负向断言的
    分句删合法键标记;同一句里「未提及 X,但 Y 仍可【key】」的后半句引用保留。
    不含负向断言的分句逐字原样返回——净化不得改写正文的标点位置。
    """
    legal = set(keys)
    if not text or not legal:
        return text, 0
    dropped = 0
    out: list[str] = []
    for match in _CLAUSE_RE.finditer(text):
        clause = match.group(0)
        if not clause:
            continue
        has_meta = any(marker in clause for marker in _NEGATIVE_MARKERS)
        has_content = any(marker in clause for marker in _CONTENT_NEGATIVE) and bool(
            _DOC_SUBJECT.search(clause)
        )
        if has_meta or has_content:

            def _drop(mark: re.Match[str]) -> str:
                nonlocal dropped
                if mark.group(1).strip() in legal:
                    dropped += 1
                    return ""
                return mark.group(0)

            clause = _MARK_RE.sub(_drop, clause)
        out.append(clause)
    return "".join(out), dropped


def surviving_markers(text: str) -> list[str]:
    """正文中的存活标记(按出现序去重)——sources 投影的输入(纯函数)。"""
    out: list[str] = []
    for m in _MARK_RE.finditer(text):
        token = m.group(1).strip()
        if token not in out:
            out.append(token)
    return out

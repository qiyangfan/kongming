"""文档答案子句-来源覆盖检查(纯函数):不调用模型,只比对检索计划与 sources。"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, cast

_EXTENSION = re.compile(r"\.(?:md|markdown|pdf|docx?|txt|html?|rst)$")
_PUNCT = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")


def doc_key(value: str) -> str:
    """文档名/目标键归一口径:大小写、扩展名、标点与英文复数尾 s。"""
    text = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    text = _EXTENSION.sub("", text)
    text = _PUNCT.sub("", text)
    if len(text) > 4 and text.isascii() and text.endswith("s"):
        text = text[:-1]
    return text


def _plan_clauses(plan: dict[str, object] | None) -> list[dict[str, Any]]:
    """计划 → 子句行;非法/缺失形态返回空(按无链接降级)。"""
    if not isinstance(plan, dict):
        return []
    raw = plan.get("clauses")
    if not isinstance(raw, list):
        return []
    return [
        cast("dict[str, Any]", item) for item in cast("list[object]", raw) if isinstance(item, dict)
    ]


def _source_keys(sources: list[dict[str, str]]) -> set[str]:
    """sources → 文档键集;doc_name 缺失时从 source_ref 的 § 前段取。"""
    keys: set[str] = set()
    for source in sources:
        name = str(source.get("doc_name") or "")
        if not name:
            name = str(source.get("source_ref") or "").split(" §")[0]
        key = doc_key(name)
        if key:
            keys.add(key)
    return keys


def has_new_sources(previous: list[dict[str, str]], current: list[dict[str, str]]) -> bool:
    """二次答案是否新增了合法来源文档键(未新增时不应采纳)。"""
    return bool(_source_keys(current) - _source_keys(previous))


def coverage(
    plan: dict[str, object] | None, sources: list[dict[str, str]]
) -> tuple[int, list[dict[str, Any]]]:
    """返回 (已覆盖子句数, 缺失子句);无计划子句时按 0/空处理。"""
    clauses = _plan_clauses(plan)
    keys = _source_keys(sources)
    covered = 0
    missing: list[dict[str, Any]] = []
    for clause in clauses:
        target = doc_key(str(clause.get("target_key") or clause.get("title") or ""))
        ok = target in keys if target else bool(keys)
        if ok:
            covered += 1
        else:
            missing.append(clause)
    return covered, missing


def should_retake(plan: dict[str, object] | None, missing: list[dict[str, Any]]) -> bool:
    """缺失才补检;缺失项没有可检索目标(纯无链接形态)时不付双倍成本。"""
    if not missing:
        return False
    return any(doc_key(str(item.get("target_key") or item.get("title") or "")) for item in missing)


def gap_queries(missing: list[dict[str, Any]], *, limit: int = 2) -> list[str]:
    """缺失子句 + 目标标题 → 补充查询(去重、上限 2)。"""
    out: list[str] = []
    for item in missing:
        text = str(item.get("text") or "").strip()
        title = str(item.get("title") or "").strip()
        query = f"{text} {title}".strip()
        if query and query not in out:
            out.append(query)
        if len(out) >= limit:
            break
    return out

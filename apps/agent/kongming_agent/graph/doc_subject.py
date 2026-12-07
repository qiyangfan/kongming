"""文档来源的标题主体解析与同主体候选收集(纯函数)。"""


def split_source_ref(source_ref: str) -> tuple[str, str]:
    """来源引用 → (文档名, 章节标题)。两侧解析共用,避免各写一份分隔符口径。"""
    doc_name, _, section = str(source_ref).partition(" §")
    return doc_name, section


def source_subject(source_ref: str) -> str:
    """来源引用里的标题主体(「编号 — 主体」的尾部;缺失返回空)。

    只认破折号「—」(标题主体约定的分隔符):en dash 与「 - 」会误切年份区间
    (2019–2021)与连字符标题(附录 - 修订记录),把不同文档判成同主体。
    尾段以数字开头(年份/序号)时同样不认。
    """
    _, section = split_source_ref(source_ref)
    if "—" not in section:
        return ""
    tail = section.rsplit("—", 1)[1].strip()
    if len(tail) < 2 or tail[0].isdigit():
        return ""
    return tail


def same_subject_docs(doc_hints: list[dict[str, str]]) -> list[str]:
    """按首个来源的标题主体收集同主体文档名(供枚举题提示,不直接当引用)。"""
    if not doc_hints:
        return []
    subject = source_subject(str(doc_hints[0].get("source_ref") or ""))
    if not subject:
        return []
    docs: list[str] = []
    for hit in doc_hints:
        ref = str(hit.get("source_ref") or "")
        doc, _ = split_source_ref(ref)
        if doc and source_subject(ref) == subject and doc not in docs:
            docs.append(doc)
    return docs if len(docs) >= 2 else []

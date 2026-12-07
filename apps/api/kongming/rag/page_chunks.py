"""视觉页块 → 父子块(页/块引用、表格独立、图片只保留 caption)。

文本页同样先转成 paragraph 块进入本函数;视觉页块来自 agent 的严格
schema。父块按标题/表格边界分组,子块复用文档分块器滑窗口径。
"""

from typing import Any, cast

from kongming.rag.chunker import MAX_PARENT_BLOCKS, TooManyChunks, split_children


def _block_text(block: dict[str, Any]) -> str:
    """块的可引用文本;table 用行列文本,figure 仅 caption。"""
    kind = str(block.get("type") or "")
    if kind == "table":
        caption = str(block.get("caption") or "").strip()
        rows = cast("list[list[object]]", block.get("rows") or [])
        body = "\n".join(" | ".join(str(cell) for cell in row) for row in rows if row)
        return f"{caption}\n{body}".strip() if caption else body
    if kind == "figure":
        return str(block.get("caption") or "").strip()
    return str(block.get("text") or "").strip()


def _group_blocks(blocks: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """标题/表格开新组;段落、列表、图片沿用当前组(无组时自开)。"""
    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for block in blocks:
        kind = str(block.get("type") or "")
        if kind == "title" or kind == "table" or not current:
            if current:
                groups.append(current)
            current = [block]
            if kind == "table":
                groups.append(current)
                current = []
        else:
            current.append(block)
    if current:
        groups.append(current)
    return groups


def build_page_chunks(  # pylint: disable=too-many-locals  # 页/块/引用分组逐项对应
    doc_name: str, pages: list[dict[str, Any]], *, sentence_boundary: bool = False
) -> list[dict[str, object]]:
    """页结构 → 扁平父子块;每块带 page_start/page_end/block_seq。

    pages=[{page_no, blocks:[{type,text,rows,caption}]}];空页已由路由跳过。
    表格作为独立父块且子块保留行列文本;figure 只收 caption,不收图片描述。
    """
    out: list[dict[str, object]] = []
    seq = 0
    for page in pages:
        page_no = int(page["page_no"])
        blocks = cast("list[dict[str, Any]]", page.get("blocks") or [])
        if not blocks:
            continue
        for group in _group_blocks(blocks):
            texts = [t for b in group if (t := _block_text(b))]
            if not texts:
                continue
            title = str(group[0].get("text") or "")[:20] if group[0].get("type") == "title" else ""
            parent_text = "\n\n".join(texts)
            block_seq = next((i for i, b in enumerate(blocks) if b is group[0]), 0)
            source_ref = f"{doc_name} §p{page_no} b{block_seq + 1}{title}"
            parent_seq = seq
            out.append(
                {
                    "level": "PARENT",
                    "seq": parent_seq,
                    "parent_seq": None,
                    "content": parent_text,
                    "source_ref": source_ref,
                    "page_start": page_no,
                    "page_end": page_no,
                    "block_seq": block_seq,
                }
            )
            seq += 1
            table = any(b.get("type") == "table" for b in group)
            child_texts = (
                [parent_text]
                if table
                else split_children(parent_text, sentence_boundary=sentence_boundary)
            )
            for child in child_texts:
                if not child.strip():
                    continue
                out.append(
                    {
                        "level": "CHILD",
                        "seq": seq,
                        "parent_seq": parent_seq,
                        "content": child,
                        "source_ref": source_ref,
                        "page_start": page_no,
                        "page_end": page_no,
                        "block_seq": block_seq,
                    }
                )
                seq += 1
    parents = sum(1 for c in out if c["level"] == "PARENT")
    if parents > MAX_PARENT_BLOCKS:
        raise TooManyChunks(f"父块数超上限({MAX_PARENT_BLOCKS})")
    return out

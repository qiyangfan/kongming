"""页/块感知分块:页级引用、表格独立、figure 只收 caption。"""

from kongming.rag.page_chunks import build_page_chunks


def _pages() -> list[dict[str, object]]:
    return [
        {
            "page_no": 1,
            "blocks": [
                {"type": "title", "text": "第一章"},
                {"type": "paragraph", "text": "正文段落。"},
                {
                    "type": "table",
                    "rows": [["列1", "列2"], ["值1", "值2"]],
                    "caption": "表一",
                },
                {"type": "figure", "caption": "图一"},
                {"type": "paragraph", "text": "图后说明。"},
            ],
        },
        {"page_no": 2, "blocks": []},
    ]


def test_page_chunks_have_page_refs_and_table_boundary() -> None:
    chunks = build_page_chunks("文档.pdf", _pages())  # type: ignore[arg-type]
    parents = [c for c in chunks if c["level"] == "PARENT"]
    children = [c for c in chunks if c["level"] == "CHILD"]
    assert len(parents) == 3
    assert len(children) >= 3
    assert all(c["page_start"] == 1 and c["page_end"] == 1 for c in parents)
    assert all("§p1 b" in str(c["source_ref"]) for c in chunks)
    table_parent = next(c for c in parents if "列1" in str(c["content"]))
    assert "值1" in str(table_parent["content"])
    table_child = next(c for c in children if "列1" in str(c["content"]))
    assert " | " in str(table_child["content"])
    figure_texts = [str(c["content"]) for c in chunks if "图一" in str(c["content"])]
    assert figure_texts and all("图一" in t for t in figure_texts)


def test_figure_description_is_not_citable() -> None:
    pages = [
        {
            "page_no": 1,
            "blocks": [{"type": "figure", "caption": "图题", "text": "图片描述"}],
        }
    ]
    chunks = build_page_chunks("文档.pdf", pages)  # type: ignore[arg-type]
    assert chunks and all("图片描述" not in str(c["content"]) for c in chunks)
    assert any("图题" in str(c["content"]) for c in chunks)


def test_empty_page_skipped() -> None:
    chunks = build_page_chunks("文档.pdf", [{"page_no": 1, "blocks": []}])  # type: ignore[list-item]
    assert chunks == []

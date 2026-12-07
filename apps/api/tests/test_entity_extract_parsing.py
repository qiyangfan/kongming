"""抽取器响应解析与并发汇总:容错解析、并发上限与行序确定。"""

# pyright: reportPrivateUsage=false

import asyncio

import pytest

from kongming.rag.chunker import chunk_document
from kongming.rag.documents_service import _collect_all_entity_rows, _group_parent_children
from kongming.rag.entity_extract import EntityExtractError, _json_dict


def test_json_dict_tolerates_surrounding_noise() -> None:
    raw = '好的,结果如下:\n```json\n{"entities": [[{"name": "ACME", "type": "ORG"}]]}\n```\n以上。'
    assert _json_dict(raw, "x") == {"entities": [[{"name": "ACME", "type": "ORG"}]]}


def test_json_dict_extracts_outermost_object() -> None:
    raw = '前缀 {"entities": []} 尾巴'
    assert _json_dict(raw, "x") == {"entities": []}


def test_json_dict_still_rejects_broken_payload() -> None:
    with pytest.raises(EntityExtractError, match="报文畸形"):
        _json_dict("完全不是 JSON", "x")


class _ConcurrencyExtractor:
    """记录并发峰值;每个子块回一个以父块首行为标记的实体。"""

    def __init__(self) -> None:
        self.inflight = 0
        self.peak = 0

    async def extract(
        self, parent_text: str, child_texts: list[str]
    ) -> list[list[tuple[str, str]]]:
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            await asyncio.sleep(0.01)
            marker = parent_text.splitlines()[0]
            return [[(marker, "ORG")] for _ in child_texts]
        finally:
            self.inflight -= 1

    async def query_entities(self, question: str, *, max_entities: int = 8) -> list[str]:
        return []


async def test_collect_all_entity_rows_concurrent_and_ordered() -> None:
    body = "\n".join(f"# 第{i}节\n\n内容{i}。" for i in range(8))
    chunks = chunk_document("并发.md", body)
    # 落库行才有 chunk id;这里补合成 id 让汇总链路可跑
    for index, chunk in enumerate(chunks):
        if chunk.get("level") == "CHILD":
            chunk["id"] = f"child-{index}"
    expected: list[str] = []
    for parent, children in _group_parent_children(chunks):
        marker = str(parent["content"]).splitlines()[0]
        expected.extend([marker] * len(children))

    extractor = _ConcurrencyExtractor()
    rows = await _collect_all_entity_rows(extractor, chunks)

    # 行序按父块顺序,不受并发完成先后影响
    assert [name for _cid, name, _norm, _role in rows] == expected
    assert 1 < extractor.peak <= 4  # 默认并发上限 4

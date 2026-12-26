"""文档多跳召回降级:子问/第三跳单路异常不得阻断原问结果。"""
# pyright: reportPrivateUsage=false

from typing import Any, cast

from kongming.rag.documents_recall import bridge_pronoun_mentions
from kongming.rag.documents_retrieval import _recall_stage

_QUESTION = "Service 如何更新端点?它引用哪些 Pod?"
_SUBQUERIES = ["Service 如何更新端点", "它引用哪些 Pod"]


class _Embedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2] for _ in texts]


class _Repo:
    """最小文档仓储替身:原问命中 p0,可指定某个子问/第三跳全文查询失败。"""

    def __init__(self, *, fail_exact: str | None = None, fail_contains: str | None = None) -> None:
        self.fail_exact = fail_exact
        self.fail_contains = fail_contains
        self.parents = {
            "p0": {
                "id": "p0",
                "document_id": "d0",
                "seq": 0,
                "source_ref": "服务.md §1",
                "content": "参见 EndpointSlice 文档",
            }
        }

    async def recall_children_vector(self, **_kw: Any) -> list[dict[str, Any]]:
        return [{"id": "c0", "parent_id": "p0", "source_ref": "服务.md §1", "score": 0.1}]

    async def recall_children_fulltext(self, *, question: str, **_kw: Any) -> list[dict[str, Any]]:
        if question == self.fail_exact or (
            self.fail_contains is not None and self.fail_contains in question
        ):
            raise RuntimeError("fulltext down")
        return [{"id": "c0", "parent_id": "p0", "source_ref": "服务.md §1", "score": 0.5}]

    async def fetch_parents(self, *, tenant_id: str, parent_ids: list[str]) -> list[dict[str, Any]]:
        del tenant_id
        return [self.parents[pid] for pid in parent_ids if pid in self.parents]

    async def list_documents(self, **_kw: Any) -> list[dict[str, Any]]:
        return [
            {"id": "d0", "doc_name": "服务.md"},
            {"id": "d1", "doc_name": "EndpointSlice.md"},
        ]

    async def recall_parents_vector_in_documents(self, **_kw: Any) -> list[dict[str, Any]]:
        return []

    async def links_for_documents(self, **_kw: Any) -> list[dict[str, Any]]:
        return []


async def test_subquery_recall_failure_keeps_original_results() -> None:
    """子问召回异常按空路处理,原问父块照常返回,不把整次检索打成空。"""
    stage = await _recall_stage(
        cast("Any", _Repo(fail_exact=_SUBQUERIES[1])),
        cast("Any", _Embedder()),
        tenant_id="t",
        datasource_key="d",
        question=_QUESTION,
    )
    assert stage["query_decomposition"] == _SUBQUERIES
    assert stage["parent_ids"] == ["p0"]


async def test_pronoun_bridge_failure_keeps_original_order() -> None:
    """第三跳桥接召回失败:按规格回退原父块序,不向上抛异常。"""
    out = await bridge_pronoun_mentions(
        cast("Any", _Repo(fail_contains="EndpointSlice")),
        cast("Any", _Embedder()),
        tenant_id="t",
        datasource_key="d",
        subqueries=_SUBQUERIES,
        parent_ids=["p0"],
        fused=["c0"],
        id_to_parent={"c0": "p0"},
        child_top_k=8,
        parent_top_k=12,
    )
    assert out == ["p0"]

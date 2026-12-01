"""文档多跳召回:问句切分与父块融合的纯函数口径。"""

from kongming.rag.documents_multihop import (
    merge_multihop_parent_ids,
    split_compound_queries,
)
from kongming.rag.documents_recall import (
    mentioned_unseen_titles,
    merge_expanded_parent_ids,
    pronoun_clause,
)


def test_split_compound_queries_keeps_clause_order() -> None:
    parts = split_compound_queries("Service 更新哪个端点?它引用哪些 Pod?")
    assert parts == ["Service 更新哪个端点", "它引用哪些 Pod"]


def test_split_compound_queries_ignores_single_question() -> None:
    assert split_compound_queries("Pod 中的多个容器共享哪些资源?") == []
    assert split_compound_queries("没有问号的问题") == []


def test_split_compound_queries_caps_subqueries() -> None:
    parts = split_compound_queries("a?b?c?d?e?")
    assert parts == ["a", "b", "c"]


def test_merge_keeps_original_top3_then_fills_from_subqueries() -> None:
    original = ["o1", "o2", "o3", "o4", "o5"]
    subquery_lists = [["s1", "o4"], ["s2", "s1"], ["s3"]]
    merged = merge_multihop_parent_ids(original, subquery_lists, top_k=5)
    assert merged[:3] == ["o1", "o2", "o3"]
    # s2 在第二条子问列第 1 名,优先级高于首条子问列第 2 名的 o4
    assert merged == ["o1", "o2", "o3", "s1", "s2"]


def test_merge_without_subqueries_is_identity_slice() -> None:
    original = ["o1", "o2", "o3", "o4"]
    assert merge_multihop_parent_ids(original, [], top_k=3) == ["o1", "o2", "o3"]


def test_merge_fills_from_original_when_subqueries_insufficient() -> None:
    merged = merge_multihop_parent_ids(["o1", "o2", "o3", "o4", "o5"], [["s1"]], top_k=5)
    assert merged == ["o1", "o2", "o3", "s1", "o4"]


def test_pronoun_clause_only_looks_after_first_clause() -> None:
    assert pronoun_clause(["它是什么", "Service 引用哪些对象"]) is None
    assert pronoun_clause(["Service 如何更新端点", "它引用哪些 Pod"]) == "它引用哪些 Pod"


def test_mentioned_unseen_titles_ignores_covered_docs() -> None:
    parents = [{"document_id": "d1", "content": "参见 EndpointSlice 文档"}]
    docs = [
        {"id": "d1", "doc_name": "服务.md"},
        {"id": "d2", "doc_name": "EndpointSlice.md"},
    ]
    assert mentioned_unseen_titles(parents, docs) == ["EndpointSlice"]


def test_merge_expanded_replaces_tail_and_dedupes() -> None:
    assert merge_expanded_parent_ids(["a", "b", "c"], ["x"], top_k=3) == ["a", "b", "x"]
    assert merge_expanded_parent_ids(["a", "b", "c"], ["b"], top_k=3) == ["a", "b"]

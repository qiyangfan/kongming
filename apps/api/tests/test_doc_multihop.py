"""文档多跳召回:问句切分与父块融合的纯函数口径。"""

# pyright: reportPrivateUsage=false

from kongming.rag.doc_links import normalize_match_text
from kongming.rag.documents_ingest import _order_bridge_rows
from kongming.rag.documents_multihop import (
    merge_multihop_parent_ids,
    split_compound_queries,
)
from kongming.rag.documents_recall import (
    mentioned_unseen_titles,
    merge_bridge_parent_ids,
    merge_expanded_parent_ids,
    pronoun_clause,
)
from kongming.rag.documents_retrieval import (
    _locator_overlap_score,
    is_multihop_question,
)


def test_split_compound_queries_keeps_clause_order() -> None:
    parts = split_compound_queries("Service 更新哪个端点?它引用哪些 Pod?")
    assert parts == ["Service 更新哪个端点", "它引用哪些 Pod"]


def test_split_compound_queries_contrast_cue() -> None:
    parts = split_compound_queries(
        "Does the Sporting News article suggest a fixed profit while the CBSSports.com "
        "article indicates spread betting?"
    )
    assert parts == [
        "Does the Sporting News article suggest a fixed profit",
        "the CBSSports.com article indicates spread betting",
    ]


def test_split_compound_queries_does_not_split_quoted_evidence() -> None:
    question = (
        'The filing states: "the company entered into an agreement while the market '
        'remained volatile and the counterparty stayed unnamed". Which other filing?'
    )
    assert split_compound_queries(question) == []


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


def test_merge_expanded_replaces_tail_and_dedupes() -> None:
    assert merge_expanded_parent_ids(["a", "b", "c"], ["x"], top_k=3) == ["a", "b", "x"]
    assert merge_expanded_parent_ids(["a", "b", "c"], ["b"], top_k=3) == ["a", "b"]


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


def test_mentioned_unseen_titles_is_case_insensitive() -> None:
    parents = [{"document_id": "d1", "content": "see ENDPOINTSLICE for details"}]
    docs = [
        {"id": "d1", "doc_name": "服务.md"},
        {"id": "d2", "doc_name": "EndpointSlice.md"},
    ]
    assert mentioned_unseen_titles(parents, docs) == ["EndpointSlice"]


def test_english_multihop_cues_trigger_graph() -> None:
    assert is_multihop_question("Which other companies' 8-K filings name that entity?")
    assert is_multihop_question("Does article A say X while article B says Y?")
    assert not is_multihop_question("What is the weather today?")


def test_merge_bridge_parents_reserves_slots() -> None:
    merged = merge_bridge_parent_ids(
        ["a", "b", "c", "d", "e"], ("x", "y"), top_k=4, keep_original=1
    )
    assert merged == ["a", "x", "y", "b"]


def test_locator_overlap_prefers_exact_registration() -> None:
    question = "在 Fort Myers（Florida）发生事故的飞机（注册号 N515NK）"
    right = "Fort Myers, Florida Registration: N515NK"
    wrong = "Fort Lauderdale Registration: N670NK"
    assert _locator_overlap_score(question, right) > _locator_overlap_score(question, wrong)


def test_split_compound_queries_ignores_corner_quote_cues() -> None:
    question = "文档写道:「A 与 B 相比更稳定,而 C 需要额外配置」。它是什么?"
    assert split_compound_queries(question) == []


def test_english_multihop_cue_inside_quote_does_not_trigger() -> None:
    question = '文档写道:"A is stable while B needs extra setup". 它是什么?'
    assert not is_multihop_question(question)


def test_order_bridge_rows_prefers_earliest_evidence() -> None:
    title = {"source_ref": "d.md §1", "parent_id": "t"}
    late = {"source_ref": "d.md §9", "parent_id": "late", "parent_seq": 30}
    early = {"source_ref": "d.md §4", "parent_id": "early", "parent_seq": 12}
    rows = _order_bridge_rows([title], [late, early])
    assert [row["parent_id"] for row in rows] == ["t", "early", "late"]


def test_mentioned_unseen_titles_not_truncated_at_512() -> None:
    parents = [{"document_id": "d1", "content": "x" * 600 + " EndpointSlice"}]
    docs = [
        {"id": "d1", "doc_name": "服务.md"},
        {"id": "d2", "doc_name": "EndpointSlice.md"},
    ]
    assert mentioned_unseen_titles(parents, docs) == ["EndpointSlice"]


def test_normalize_match_text_keeps_long_body() -> None:
    assert "endpointslice" in normalize_match_text("x" * 600 + " EndpointSlice")


def test_locator_overlap_score_not_truncated_at_512() -> None:
    question = "飞机注册号 N515NK"
    content = "x" * 600 + " Registration: N515NK"
    assert _locator_overlap_score(question, content) > 0


def test_locator_overlap_cjk_uses_normalized_content_and_runs() -> None:
    """中文二字组与字母数字同口径:正文隔标点不丢分,问句跨字母数字不成组。"""
    question = "违约金每日多少"
    assert _locator_overlap_score(question, "违约金。每日千分之五") == _locator_overlap_score(
        question, "违约金每日千分之五"
    )
    question = "机主A市航空"
    assert _locator_overlap_score(question, "机主,市航空") == _locator_overlap_score(
        question, "机主市航空"
    )

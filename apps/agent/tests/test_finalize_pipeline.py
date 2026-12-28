"""两图标量门漂移互检:同一 1x1 数值输入,intent 图与 react 图的确定性
作答必须同形(收口编排曾平行复制,门条件已漂移过一次)。"""

import pytest

from kongming_agent.graph.finalize_pipeline import scalar_gate
from kongming_agent.graph.summary_context import scalar_summary

_CASES: list[tuple[str, list[str], list[list[object]], str]] = [
    ("整数计数", ["cnt"], [[7]], "有多少"),
    ("浮点金额", ["amount"], [[1234.5]], "总金额多少"),
    ("零值", ["stock"], [[0]], "库存还有吗"),
]


@pytest.mark.parametrize(("name", "columns", "rows", "question"), _CASES)
def test_two_graphs_scalar_gate_same_shape(
    name: str, columns: list[str], rows: list[list[object]], question: str
) -> None:
    state: dict[str, object] = {
        "question": f"原始问题-{name}",
        "generated_sql": "SELECT count(*) FROM t",
        "last_sql": "SELECT count(*) FROM t",
    }
    from_intent = scalar_summary(state, question, columns, rows)  # type: ignore[arg-type]
    from_react = scalar_gate(
        columns=columns,
        rows=rows,
        question=question,
        unit_question=str(state["question"]),
        aggregate_sql=str(state["last_sql"]),
        node="react_finalize",
    )
    assert from_intent is not None and from_react is not None
    assert from_intent == from_react


def test_non_scalar_shapes_miss_gate_identically() -> None:
    """多行/多列/非数值在两图同样不命中(门外的兜底编排各图自理)。"""
    state: dict[str, object] = {"question": "q", "generated_sql": "", "last_sql": ""}
    non_scalar: list[tuple[list[str], list[list[object]]]] = [
        (["a", "b"], [[1, 2]]),
        (["a"], [[1], [2]]),
        (["name"], [["文本"]]),
    ]
    for columns, rows in non_scalar:
        assert scalar_summary(state, "q", columns, rows) is None  # type: ignore[arg-type]
        assert (
            scalar_gate(
                columns=columns,
                rows=rows,
                question="q",
                unit_question="q",
                aggregate_sql="",
                node="react_finalize",
            )
            is None
        )

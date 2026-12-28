"""两图终态收口的共享单源:intent 图(summarize)与 react 图(finalize)共用。

两图对同一问句的作答形态必须一致;标量确定性作答门在此单源,漂移即两侧
答案形态分叉——互检测试锁双侧同形。契约应用与轮廓兜底的编排策略两图各自
保留(insights/焦点列是 intent 形态、作用域引用是 react 形态)。
"""

from __future__ import annotations

from kongming_agent import sqlguard
from kongming_agent.graph import slots


def scalar_gate(
    *,
    columns: list[str],
    rows: list[list[object]],
    question: str,
    unit_question: str,
    aggregate_sql: str,
    node: str,
) -> str | None:
    """单行单列数值的确定性作答门;非该形态返回 None。

    命中即 emit tier=scalar 契约事件并以确定性文案作答(不经模型复述)。
    调用方的门控条件(多次执行作用域、模板占位)由各图在调用前自行裁决。"""
    if len(rows) != 1 or len(columns) != 1 or len(rows[0]) != 1:
        return None
    cell = rows[0][0]
    if not slots.is_scalar_number(cell):
        return None
    text = slots.scalar_answer(
        column=columns[0],
        value=cell,
        question=question,
        unit_question=unit_question,
        aggregate=sqlguard.scalar_aggregate_kind(aggregate_sql),
    )
    slots.emit_contract_event(node=node, result=slots.ContractResult(text), tier="scalar")
    return text

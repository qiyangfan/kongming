"""问句的时间口径判定:按事件发生时间还是金额表的记账时间统计。

标签全部取自表的注释/名称与时间列元数据,不写业务词;两可时给澄清反问。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import cast

from kongming_agent.graph.clarify_options import sanitize_clarify_options
from kongming_agent.schemagraph import ROLE_AMOUNT, ROLE_EVENT, GraphTable, SchemaGraph
from kongming_agent.sqlprecheck import option_label
from kongming_agent.sqlquery import table_label

# 时间口径识别:只处理明确的「按/每 + 时间单位」形态,避免把「上个月」一类
# 过滤条件误当分组口径。标签全部来自表的注释/名称,不写业务词。
_TIME_UNITS = (
    "monthly",
    "quarterly",
    "weekly",
    "daily",
    "yearly",
    "month",
    "quarter",
    "week",
    "day",
    "year",
    "月份",
    "季度",
    "月",
    "年",
    "周",
    "日",
    "天",
)
_GROUPING_MARKS = ("按", "每", "by", "per", "each")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_TIME_WINDOW_CHARS = 10
_COMMENT_HEAD = r"[（(\-—:：,，;；/、\s]"


def temporal_column(table: GraphTable, name: str) -> bool:
    """列名/类型呈业务时间形态;last_update 等审计时间不算事件时间。"""
    column = next((c for c in table.columns if c.name == name), None)
    if column is None:
        return False
    lowered = name.lower()
    if "update" in lowered or "modified" in lowered:
        return False
    return any(x in column.data_type.lower() for x in ("date", "time")) or lowered.endswith("_at")


def basis_labels(graph: SchemaGraph) -> tuple[set[str], set[str]]:
    """事件表/金额表的时间口径标签,全部取自表名、注释与时间列元数据。

    取注释主段的前两个汉字作为口语标签,英文取表/列名中的词;两侧共有的
    标签(如 date)不参与判定,避免把通用词当口径。
    """
    event: set[str] = set()
    amount: set[str] = set()
    for table in graph.tables:
        if table.role not in (ROLE_EVENT, ROLE_AMOUNT):
            continue
        temporal = [c for c in table.columns if temporal_column(table, c.name)]
        if not temporal:
            continue
        labels: set[str] = set()
        labels.update(_text_labels(table.table_name))
        labels.update(_text_labels(table.comment))
        for column in temporal:
            labels.update(_text_labels(column.name))
            labels.update(_text_labels(column.comment))
        if table.role == ROLE_EVENT:
            event.update(labels)
        else:
            amount.update(labels)
    shared = event & amount
    return event - shared, amount - shared


def _text_labels(text: str) -> set[str]:
    """从一段名称/注释提取可用于问句匹配的标签。"""
    raw = text.strip()
    if not raw:
        return set()
    head = re.split(_COMMENT_HEAD, raw, maxsplit=1)[0].strip()
    if not head:
        return set()
    labels = {head.lower()} if len(head) >= 2 else set[str]()
    labels.update(cast("list[str]", re.findall(r"[a-z_]{3,}", head.lower())))
    if len(head) >= 2 and _CJK.match(head[:2]):
        labels.add(head[:2])
    return {label for label in labels if len(label) >= 2}


def time_grouping_index(question: str) -> int | None:
    """问句中最早出现的「按/每 + 时间单位」分组词位置;过滤型「上个月」不算。"""
    lower = question.lower()
    hits: list[int] = []
    for unit in _TIME_UNITS:
        start = 0
        while True:
            index = lower.find(unit, start)
            if index < 0:
                break
            before = lower[max(0, index - 4) : index]
            if unit in ("monthly", "quarterly", "weekly", "daily", "yearly") or any(
                mark in before for mark in _GROUPING_MARKS
            ):
                hits.append(index)
            start = index + len(unit)
    return min(hits) if hits else None


def time_basis_hint(question: str, graph: SchemaGraph) -> str:
    """分组词前的时间口径线索:event / amount / 空(未明确或两可)。"""
    if not graph.complete:
        return ""
    event, amount = basis_labels(graph)
    if not event or not amount:
        return ""
    index = time_grouping_index(question)
    if index is None:
        return ""
    window = question.lower()[max(0, index - _TIME_WINDOW_CHARS) : index]
    event_hit = any(label in window for label in event)
    amount_hit = any(label in window for label in amount)
    if event_hit != amount_hit:
        return "event" if event_hit else "amount"
    return ""


def time_basis_clarification(question: str, graph: SchemaGraph) -> tuple[str, list[str]] | None:
    """事件与金额时间口径两可时返回反问和对应的两条自足选项。"""
    if not graph.complete:
        return None
    event_tables = [
        t
        for t in graph.tables
        if t.role == ROLE_EVENT and any(temporal_column(t, c.name) for c in t.columns)
    ]
    amount_tables = [
        t
        for t in graph.tables
        if t.role == ROLE_AMOUNT and any(temporal_column(t, c.name) for c in t.columns)
    ]
    if not event_tables or not amount_tables:
        return None
    event_labels, amount_labels = basis_labels(graph)
    lower = question.lower()
    if not any(label in lower for label in event_labels):
        return None
    if not any(label in lower for label in amount_labels):
        return None
    if time_grouping_index(question) is None or time_basis_hint(question, graph):
        return None
    event_name = table_label(event_tables[0])
    amount_name = table_label(amount_tables[0])
    event_time = _temporal_labels(event_tables)
    amount_time = _temporal_labels(amount_tables)
    event_option = f"按{option_label(event_name)}（{event_time}）统计"
    amount_option = f"按{option_label(amount_name)}（{amount_time}）统计"
    options = sanitize_clarify_options(
        [
            f"请按{option_label(event_name)}（{event_time}）统计：{question}",
            f"请按{option_label(amount_name)}（{amount_time}）统计：{question}",
        ]
    )
    return (
        f"请确认时间口径：{event_option}，还是{amount_option}？",
        options,
    )


def _temporal_labels(tables: Sequence[GraphTable]) -> str:
    labels: list[str] = []
    for table in tables:
        for column in table.columns:
            if not temporal_column(table, column.name):
                continue
            head = re.split(_COMMENT_HEAD, column.comment.strip(), maxsplit=1)[0].strip()
            label = head or column.name
            if label not in labels:
                labels.append(label)
            if len(labels) >= 3:
                return "或".join(labels)
    return "或".join(labels) or "时间"

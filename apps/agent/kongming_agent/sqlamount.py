"""收入/实付类金额的来源校验:问句要交易金额时,聚合必须取自金额角色表。

把定价、单价一类列相加当作收入,是「数值长得像金额」造成的确定性错误。金额
角色(带金额列且外键指向事件表)由 Schema 图按结构给出,规则不认识具体表名;
没有金额角色表或角色无法判定时不做猜测性拒绝。
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from kongming_agent.schemagraph import ROLE_AMOUNT, ROLE_EVENT, SchemaGraph, TableKey
from kongming_agent.sqlquery import Refs, local_tables, resolve_column, table_refs
from kongming_agent.sqlsemantic import SemanticGuardResult, Violation

CATEGORY_AMOUNT_SOURCE = "AMOUNT_SOURCE_MISMATCH"

# 问句的交易金额语义:实收、实付、营收一类词。租金、定价、单价不在其中,
# 它们本来就可以合法地落在非金额表的数值列上。
_TRANSACTION_WORDS = (
    "收入",
    "营收",
    "营业额",
    "销售额",
    "流水",
    "实收",
    "实付",
    "收款",
    "付款",
    "支付",
    "消费",
    "支出",
    "开销",
    "花费",
    "revenue",
    "sales",
    "income",
    "spending",
    "spent",
    "paid",
)
# 问句明确在说定价口径(如「按定价计算的租金收入」)时不判:那本就不是实际交易金额。
_PRICE_WORDS = ("定价", "单价", "标价", "price")
_MONEY_TYPES = ("numeric", "decimal", "double", "real", "money", "float")


def validate_amount_source(sql: str, graph: SchemaGraph, question: str) -> SemanticGuardResult:
    """执行前校验:问句要交易金额而聚合取自非金额表时给出定向修正。"""
    if not graph.complete or not graph.tables or not _asks_transaction_amount(question):
        return SemanticGuardResult(passed=True)
    try:
        expression = sqlglot.parse_one(sql, dialect="postgres")
    except SqlglotError:
        return SemanticGuardResult(passed=True)
    aliases, _tables = table_refs(expression, graph)
    refs = Refs(expression, graph, aliases, set())
    violations: list[Violation] = []
    for select in expression.find_all(exp.Select):
        violation = _select_violation(refs, select)
        if violation is not None and violation not in violations:
            violations.append(violation)
    return SemanticGuardResult(passed=not violations, violations=tuple(violations))


def _asks_transaction_amount(question: str) -> bool:
    lower = question.lower()
    if not any(word in lower for word in _TRANSACTION_WORDS):
        return False
    return not any(word in lower for word in _PRICE_WORDS)


def _role(graph: SchemaGraph, key: TableKey) -> str | None:
    table = graph.table(key)
    return table.role if table is not None else None


def _select_violation(refs: Refs, select: exp.Select) -> Violation | None:
    """单个 SELECT 的金额来源;本层已从金额表取数时,其余聚合列不再追究。"""
    local = local_tables(select, refs.aliases)
    events = sorted(key for key in local if _role(refs.graph, key) == ROLE_EVENT)
    if not events:
        return None
    amount_table = _linked_amount_table(refs.graph, events)
    if amount_table is None:
        return None
    sourced, off_source = _aggregate_sources(refs, select, local)
    if sourced or not off_source:
        return None
    key, column = off_source[0]
    return Violation(
        category=CATEGORY_AMOUNT_SOURCE,
        detail=f"问句要的是收入/实付类金额,却对非金额表 {key[0]}.{key[1]} 的 {column} 聚合",
        guidance=(
            f"收入/实付类金额取自金额表 {amount_table[0]}.{amount_table[1]} 的金额列"
            f"({_money_columns(refs.graph, amount_table)});定价、单价类列不是实际交易金额"
        ),
    )


def _linked_amount_table(graph: SchemaGraph, events: list[TableKey]) -> TableKey | None:
    """经外键指向本次查询事件表的金额角色表。"""
    for table in graph.tables:
        if table.role == ROLE_AMOUNT and any(
            fk.target_key in events for fk in graph.outgoing(table.key)
        ):
            return table.key
    return None


def _aggregate_sources(
    refs: Refs, select: exp.Select, local: set[TableKey]
) -> tuple[bool, list[tuple[TableKey, str]]]:
    """返回(是否已有金额表来源, 取自非金额表的聚合列)。只看本层 SELECT 的聚合。"""
    sourced = False
    off_source: list[tuple[TableKey, str]] = []
    for aggregate in select.find_all(exp.Sum, exp.Avg, exp.Min, exp.Max):
        if aggregate.find_ancestor(exp.Select) is not select:
            continue
        for column in aggregate.this.find_all(exp.Column):
            key = resolve_column(refs, column, local)
            if key is None:
                continue
            if _role(refs.graph, key) == ROLE_AMOUNT:
                sourced = True
            else:
                off_source.append((key, column.name))
    return sourced, off_source


def _money_columns(graph: SchemaGraph, key: TableKey) -> str:
    """金额角色表里可作交易金额的列:金额类型,且不是主键或外键列。"""
    table = graph.table(key)
    if table is None:
        return "金额列"
    keys = set(table.primary_key) | {c for fk in graph.outgoing(key) for c in fk.source_columns}
    names = [
        column.name
        for column in table.columns
        if column.name not in keys and any(t in column.data_type.lower() for t in _MONEY_TYPES)
    ]
    return "/".join(names) or "金额列"


__all__ = ["CATEGORY_AMOUNT_SOURCE", "validate_amount_source"]

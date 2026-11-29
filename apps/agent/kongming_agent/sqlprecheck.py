"""执行前语义预检的扩展规则与确定性 SQL 修复。

从主校验模块拆出的纯结构规则:JOIN 两侧键语义、问句多排序键下限,以及
SELECT DISTINCT 排序键修复。只依赖 sqlglot 与 schema 图,不访问数据库。
"""

from __future__ import annotations

import re
from typing import Any, Protocol

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from kongming_agent.schemagraph import SchemaGraph, TableKey

CATEGORY_JOIN_KEY = "JOIN_KEY_MISMATCH"
CATEGORY_SORT_KEYS = "SORT_KEYS_MISSING"
CATEGORY_RANKING = "RANKING_FILTER_MISSING"
_IDENTIFIER_NAME_RE = re.compile(r"(^id$|_id$|_code$|_no$|_number$|_key$)", re.IGNORECASE)
_DESCRIPTOR_NAME_RE = re.compile(
    r"(name|title|description|label|comment|remark|text)$", re.IGNORECASE
)
_SORT_CLAUSE_RE = re.compile(r"按([^。；;，,]+?)(?:排序|排列)")
_SORT_SPLIT_RE = re.compile(r"和|、|及|以及")
_RANKING_RE = re.compile(r"最高|最低|最大|最小|最多|最少|前\s*\d+|top\s*\d+", re.IGNORECASE)


class _Facts(Protocol):
    """预检所需的事实视图(由主模块的查询事实对象结构满足)。"""

    expression: Any
    aliases: dict[str, TableKey | None]
    graph: SchemaGraph


def join_key_violations(facts: _Facts) -> list[tuple[str, str]]:
    """JOIN 把标识列与名称/描述列等值连接(两侧无已知关系)的违规明细。

    只按列名语义做低误报拦截:id/no/code/number/key 对 name/title/
    description 一类列不是同一业务键;同名列或有外键关系的连接一律放行。
    """
    out: list[tuple[str, str]] = []
    for join in facts.expression.find_all(exp.Join):
        on = join.args.get("on")
        if on is None:
            continue
        for eq in on.find_all(exp.EQ):
            left, right = eq.this, eq.expression
            if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
                continue
            left_key = _column_key(left, facts.aliases)
            right_key = _column_key(right, facts.aliases)
            if left_key is None or right_key is None or left_key == right_key:
                continue
            if left.name.lower() == right.name.lower():
                continue
            if _fk_links_columns(facts.graph, left_key, left.name, right_key, right.name):
                continue
            if not _id_vs_descriptor(left.name, right.name):
                continue
            out.append(
                (
                    CATEGORY_JOIN_KEY,
                    f"JOIN 把标识列 {left_key[0]}.{left_key[1]}.{left.name} 与描述列 "
                    f"{right_key[0]}.{right_key[1]}.{right.name} 等值连接,两列不是同一业务键",
                )
            )
    return out


def sort_key_violations(facts: _Facts, question: str) -> list[tuple[str, str]]:
    """问句点名多个排序键时,外层 ORDER BY 的键数不得少于问句要求。

    只做键数下限判断,不猜每个中文排序键对应哪一列;少键由自愈补全。
    """
    requested = _requested_sort_count(question)
    if requested < 2:
        return []
    select = facts.expression if isinstance(facts.expression, exp.Select) else None
    if select is None:
        return []
    order = select.args.get("order")
    keys = len(order.expressions) if isinstance(order, exp.Order) else 0
    if keys >= requested:
        return []
    return [(CATEGORY_SORT_KEYS, f"问句点名 {requested} 个排序键,ORDER BY 只有 {keys} 个")]


def ranking_violations(facts: _Facts, question: str) -> list[tuple[str, str]]:
    """问句含排名条件时,SQL 必须有 ORDER BY/MAX/MIN 体现排名口径。"""
    if _RANKING_RE.search(question) is None:
        return []
    expression = facts.expression
    if not isinstance(expression, exp.Select):
        return []
    if expression.find(exp.Max) is not None or expression.find(exp.Min) is not None:
        return []
    if expression.find(exp.Order) is not None:
        return []
    return [(CATEGORY_RANKING, "问句含最高/最低/前N等排名条件,但 SQL 缺少 ORDER BY 排名口径")]


def repair_distinct_order(sql: str) -> str | None:
    """去掉 SELECT DISTINCT 中未进投影的 ORDER BY 键。

    PostgreSQL 硬约束:SELECT DISTINCT 的 ORDER BY 表达式必须出现在投影内,
    否则执行期必然报错。这里只删除投影外的排序键,保留其余排序语义;全部
    排序键都在投影外时移除 ORDER BY。星号投影无法按列名判断投影范围,
    DISTINCT ON 的排序键决定每组保留哪一行,两者都原样返回交给后续校验,
    不能按普通 DISTINCT 删键。解析失败或无需改写返回 None。
    """
    try:
        expression = sqlglot.parse_one(sql, dialect="postgres")
    except SqlglotError:
        return None
    changed = False
    for select in expression.find_all(exp.Select):
        distinct = select.args.get("distinct")
        if distinct is None:
            continue
        if getattr(distinct, "args", {}).get("on") is not None:
            continue
        # `SELECT DISTINCT *` / `a.*` 的投影列集无法由 SELECT 行枚举;
        # 按“未进投影”删除会把合法的 ORDER BY 误删,改变 top-N 结果。
        if any(bool(getattr(item, "is_star", False)) for item in select.expressions):
            continue
        order = select.args.get("order")
        if not isinstance(order, exp.Order):
            continue
        names, sqls = _projection_sets(select)
        kept = [
            ordered for ordered in order.expressions if _order_key_projected(ordered, names, sqls)
        ]
        if len(kept) == len(order.expressions):
            continue
        changed = True
        if kept:
            order.set("expressions", kept)
        else:
            select.set("order", None)
    if not changed:
        return None
    return expression.sql(dialect="postgres")


def option_label(label: str) -> str:
    """英文表名与中文之间留空格,避免名称粘连。"""
    return f" {label}" if label.isascii() else label


def mentioned_in_question(question: str, table: object) -> bool:
    """问句是否直接点名表名或表说明(归属规则据此放行合法维度)。"""
    text = question.lower()
    for attr in ("table_name", "comment"):
        value = str(getattr(table, attr, "") or "").strip().lower()
        if len(value) >= 2 and value in text:
            return True
    return False


def _column_key(column: exp.Column, aliases: dict[str, TableKey | None]) -> TableKey | None:
    """限定列 → 表键;未限定列不参与本规则(歧义时不猜)。"""
    return aliases.get(column.table) if column.table else None


def _id_vs_descriptor(left: str, right: str) -> bool:
    return bool(
        (_IDENTIFIER_NAME_RE.search(left) and _DESCRIPTOR_NAME_RE.search(right))
        or (_IDENTIFIER_NAME_RE.search(right) and _DESCRIPTOR_NAME_RE.search(left))
    )


def _fk_links_columns(
    graph: SchemaGraph, left: TableKey, left_col: str, right: TableKey, right_col: str
) -> bool:
    """两侧列是否由已声明外键直接连接(方向不限)。"""
    for fk in graph.foreign_keys:
        if _fk_matches(fk, left, left_col, right, right_col):
            return True
        if _fk_matches(fk, right, right_col, left, left_col):
            return True
    return False


def _fk_matches(
    fk: Any, source: TableKey, source_col: str, target: TableKey, target_col: str
) -> bool:
    return (
        fk.source_key == source
        and fk.target_key == target
        and source_col in fk.source_columns
        and target_col in fk.target_columns
    )


def _projection_sets(select: exp.Select) -> tuple[set[str], set[str]]:
    """投影可命名的集合:输出名 + 完整表达式 SQL(别名源表达式也算已投影)。"""
    names = {
        item.alias_or_name.lower()
        for item in select.expressions
        if isinstance(item, (exp.Column, exp.Alias)) and item.alias_or_name
    }
    sqls = {item.sql(dialect="postgres").lower() for item in select.expressions}
    sqls.update(
        item.this.sql(dialect="postgres").lower()
        for item in select.expressions
        if isinstance(item, exp.Alias)
    )
    return names, sqls


def _order_key_projected(ordered: Any, names: set[str], sqls: set[str]) -> bool:
    """该 ORDER BY 键是否已在 DISTINCT 投影内(按序数/输出名/表达式 SQL 判定)。"""
    inner = ordered.this
    if isinstance(inner, exp.Literal) and inner.is_int:
        return True
    if isinstance(inner, exp.Column) and inner.name.lower() in names:
        return True
    return inner.sql(dialect="postgres").lower() in sqls


def _requested_sort_count(question: str) -> int:
    """问句「按 A 和 B 排序」形态的排序键数(纯文本下限估计)。"""
    match = _SORT_CLAUSE_RE.search(question)
    if match is None:
        return 0
    parts = [p.strip() for p in _SORT_SPLIT_RE.split(match.group(1)) if p.strip()]
    return len(parts)

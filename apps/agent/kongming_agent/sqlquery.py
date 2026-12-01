"""SQL AST 的表引用事实:别名映射、局部表与列引用判定,供各语义规则共用。

只解析结构,不含任何业务规则;解析失败的容忍由调用方决定。
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

from sqlglot import exp

from kongming_agent.schemagraph import GraphTable, SchemaGraph, TableKey, schema_hint_keys
from kongming_agent.sqlprecheck import mentioned_in_question

_LABEL_SPLIT = re.compile(r"[（(\-—:：,，;；/、\s]")
_QUALIFIED = re.compile(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b")


class TableRefs(Protocol):
    """语义规则读取的表引用事实;只约定这几个只读属性,不绑定具体类型。"""

    @property
    def expression(self) -> Any: ...

    @property
    def graph(self) -> SchemaGraph: ...

    @property
    def aliases(self) -> dict[str, TableKey | None]: ...

    @property
    def tables(self) -> set[TableKey]: ...

    @property
    def projection_aliases(self) -> set[str]: ...


@dataclass(frozen=True)
class Refs:
    """最小表引用事实;不依赖具体规则模块的事实类型。"""

    expression: Any
    graph: SchemaGraph
    aliases: dict[str, TableKey | None]
    tables: set[TableKey]

    @property
    def projection_aliases(self) -> set[str]:
        return {str(a.alias) for a in self.expression.find_all(exp.Alias) if a.alias}


def resolve_table(graph: SchemaGraph, schema: str, name: str) -> TableKey | None:
    """限定名直接落表;未限定名只在全图唯一时落表(跨 schema 同名属歧义)。"""
    if schema:
        key = (schema, name)
        return key if graph.table(key) is not None else None
    matches = [t.key for t in graph.tables if t.table_name == name]
    return matches[0] if len(matches) == 1 else None


def table_refs(
    expression: Any, graph: SchemaGraph
) -> tuple[dict[str, TableKey | None], set[TableKey]]:
    """返回别名→表键映射与查询涉及的图内表;CTE 名不当作表。"""
    cte_names = {cte.alias_or_name for cte in expression.find_all(exp.CTE)}
    aliases: dict[str, TableKey | None] = {}
    tables: set[TableKey] = set()
    for table in expression.find_all(exp.Table):
        if not table.db and table.name in cte_names:
            continue
        key = resolve_table(graph, str(table.db or ""), table.name)
        if key is None:
            continue
        tables.add(key)
        alias = table.alias_or_name
        previous = aliases.get(alias, key)
        aliases[alias] = key if previous == key else None
    return aliases, tables


def source_table(node: object) -> exp.Table | None:
    """FROM/JOIN 的直接表源;子查询与表函数返回其 Table 节点,由调用方判真伪。"""
    if not isinstance(node, exp.From) and not isinstance(node, exp.Join):
        return None
    this = node.this
    return this if isinstance(this, exp.Table) else None


def is_real_table(table: exp.Table) -> bool:
    """表函数(VALUES/generate_series 等)也解析成 Table,但不是图中实体表。"""
    return isinstance(table.this, exp.Identifier)


def table_key(table: exp.Table, aliases: dict[str, TableKey | None]) -> TableKey | None:
    return aliases.get(table.alias_or_name)


def local_tables(select: exp.Select, aliases: dict[str, TableKey | None]) -> set[TableKey]:
    """当前 SELECT 的直接 FROM/JOIN 表;子查询源不展开(计数从子查询出时跳过)。"""
    out: set[TableKey] = set()
    table = source_table(select.args.get("from_"))
    if table is not None and (key := table_key(table, aliases)) is not None:
        out.add(key)
    for join in cast("list[exp.Join]", select.args.get("joins") or []):
        table = source_table(join)
        if table is not None and (key := table_key(table, aliases)) is not None:
            out.add(key)
    return out


def source_is_opaque(node: object, aliases: dict[str, TableKey | None]) -> bool:
    source = source_table(node)
    if source is None or not is_real_table(source):
        return True
    return aliases.get(source.alias_or_name) is None


def has_opaque_source(select: exp.Select, aliases: dict[str, TableKey | None]) -> bool:
    """FROM/JOIN 含子查询、CTE、表函数或未解析表时,未限定列可能来自图外,
    不能据此判定列越界或归属。"""
    from_ = select.args.get("from_")
    if from_ is not None and source_is_opaque(from_, aliases):
        return True
    joins = cast("list[exp.Join]", select.args.get("joins") or [])
    return any(source_is_opaque(join, aliases) for join in joins)


def column_key(column: exp.Column, aliases: dict[str, TableKey | None]) -> TableKey | None:
    """限定列 → 表键;未限定列不参与(歧义时不猜)。"""
    return aliases.get(column.table) if column.table else None


def unqualified_key(refs: TableRefs, name: str, local: Collection[TableKey]) -> TableKey | None:
    """未限定列名只在局部表中唯一出现时落表。"""
    hits = [
        key
        for key in local
        if (table := refs.graph.table(key)) is not None and name in table.column_names()
    ]
    return hits[0] if len(hits) == 1 else None


def resolve_column(refs: TableRefs, column: exp.Column, local: set[TableKey]) -> TableKey | None:
    """列引用落表:限定列按别名,未限定列要求局部唯一且源不透明时不猜。"""
    if column.table:
        return column_key(column, refs.aliases)
    select = column.find_ancestor(exp.Select)
    if select is None or has_opaque_source(select, refs.aliases):
        return None
    return unqualified_key(refs, column.name, local)


def column_used(refs: TableRefs, key: TableKey, names: Sequence[str]) -> bool:
    """某表的这些列是否在查询中被引用(限定列按别名,未限定列按局部唯一性)。"""
    wanted = set(names)
    for column in refs.expression.find_all(exp.Column):
        if column.name not in wanted:
            continue
        if column.table:
            if refs.aliases.get(column.table) == key:
                return True
            continue
        select = column.find_ancestor(exp.Select)
        if select is None or has_opaque_source(select, refs.aliases):
            continue
        local = local_tables(select, refs.aliases)
        if key in local and unqualified_key(refs, column.name, local) == key:
            return True
    return False


def count_arg(count: exp.Count) -> tuple[Any | None, bool]:
    """COUNT 的参数列与是否去重;COUNT(*) 的参数为 None。"""
    arg = count.this
    if isinstance(arg, exp.Distinct):
        args = list(arg.expressions)
        return (args[0] if args else None), True
    if isinstance(arg, exp.Star):
        return None, False
    return arg, False


def table_label(table: GraphTable) -> str:
    """表的口语标签:说明的主段(到首个分隔符),没有说明时用表名。"""
    head = _LABEL_SPLIT.split(table.comment.strip(), maxsplit=1)[0].strip()
    return head or table.table_name


def column_label(table: GraphTable, name: str) -> str:
    """列的口语标签:列说明主段,没有说明时用列名。"""
    column = next((c for c in table.columns if c.name == name), None)
    if column is None or not column.comment.strip():
        return name
    return _LABEL_SPLIT.split(column.comment.strip(), maxsplit=1)[0].strip() or name


def join_edges(refs: TableRefs, select: exp.Select) -> set[frozenset[tuple[TableKey, str]]]:
    """本层 SELECT 里把两张表连起来的等值条件(ON/USING/WHERE);每条边是一对列引用。"""
    local = local_tables(select, refs.aliases)
    joins = cast("list[exp.Join]", select.args.get("joins") or [])
    edges: set[frozenset[tuple[TableKey, str]]] = set()
    for condition in [*(join.args.get("on") for join in joins), select.args.get("where")]:
        if condition is not None:
            edges.update(_equality_edges(refs, condition, local))
    for join in joins:
        using = join.args.get("using")
        if using is not None:
            edges.update(_using_edges(refs, local, using))
    return edges


def _equality_edges(
    refs: TableRefs, condition: Any, local: set[TableKey]
) -> set[frozenset[tuple[TableKey, str]]]:
    edges: set[frozenset[tuple[TableKey, str]]] = set()
    for eq in condition.find_all(exp.EQ):
        left, right = eq.this, eq.expression
        if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
            continue
        left_key, right_key = resolve_column(refs, left, local), resolve_column(refs, right, local)
        if left_key is not None and right_key is not None:
            edges.add(frozenset({(left_key, left.name), (right_key, right.name)}))
    return edges


def _using_edges(
    refs: TableRefs, local: set[TableKey], using: Any
) -> set[frozenset[tuple[TableKey, str]]]:
    edges: set[frozenset[tuple[TableKey, str]]] = set()
    holders = {
        name: sorted(key for key in local if _has_column(refs, key, name))
        for name in _using_names(using)
    }
    for name, keys in holders.items():
        for index, left in enumerate(keys):
            edges.update(frozenset({(left, name), (right, name)}) for right in keys[index + 1 :])
    return edges


def _using_names(using: Any) -> list[str]:
    return [identifier.name for identifier in using.find_all(exp.Identifier)]


def _has_column(refs: TableRefs, key: TableKey, name: str) -> bool:
    table = refs.graph.table(key)
    return table is not None and name in table.column_names()


_CJK = re.compile(r"[\u4e00-\u9fff]")


def names_table(graph: SchemaGraph, question: str, table: GraphTable, *, within: str = "") -> bool:
    """问句是否点名了这张表:表名或说明整词命中,或中文说明的相邻两字出现。

    恰好是别的表完整说明的两字不算(「影片」是影片表的说明,问句说「影片分类」
    并不等于点名「影片库存」);说明里嵌着 within(目标维度名)时只看余下部分
    (「到达城市」对「城市」看「到达」)。"""
    text = question.lower().strip()
    label = table_label(table).lower().strip()
    if mentioned_in_question(text, table):
        return True
    rest = (
        label.replace(within.lower(), "").strip() if within and within.lower() != label else label
    )
    if len(rest) < 2:
        return False
    if rest in text or _CJK.search(rest) is None:
        return rest in text
    others = {table_label(t).lower() for t in graph.tables} - {label}
    return any(
        rest[index : index + 2] in text and rest[index : index + 2] not in others
        for index in range(len(rest) - 1)
    )


def table_hint_line(table: GraphTable) -> str:
    """表结构清单的表头行,与控制面下发的清单同构(kongming.rag.schema_graph.format_table_hint):
    补入的表只有保持这一形态,才会被识别为清单内表并注入图事实。"""
    columns = ", ".join(
        f"{c.name}({c.data_type})" if c.data_type else c.name for c in table.columns
    )
    line = f"{table.schema_name}.{table.table_name}({columns})"
    return f"{line} -- {table.comment}" if table.comment else line


def complete_hint(schema_hint: str, error: str, graph: SchemaGraph | None) -> str:
    """自愈指令点名的表不在清单里时,补上它的结构;否则模型想改也无从下手。

    典型:语义校验指出收入应取自金额表,而金额表没有被召回。"""
    if graph is None or not error or not schema_hint.strip():
        return schema_hint
    present = schema_hint_keys(schema_hint)
    missing: list[GraphTable] = []
    for schema, name in _QUALIFIED.findall(error):
        key = (schema, name)
        table = graph.table(key)
        if table is not None and key not in present and table not in missing:
            missing.append(table)
    if not missing:
        return schema_hint
    return schema_hint.rstrip() + "\n" + "\n".join(table_hint_line(table) for table in missing)


__all__ = [
    "Refs",
    "TableRefs",
    "column_key",
    "column_label",
    "column_used",
    "complete_hint",
    "count_arg",
    "has_opaque_source",
    "is_real_table",
    "join_edges",
    "local_tables",
    "names_table",
    "resolve_column",
    "resolve_table",
    "source_is_opaque",
    "source_table",
    "table_hint_line",
    "table_key",
    "table_label",
    "table_refs",
    "unqualified_key",
]

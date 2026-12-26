"""Agent 侧结构化 Schema 图:只消费控制面下发的结构与角色,不持有任何凭证。"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

ROLE_EVENT = "event"
ROLE_AMOUNT = "amount"
ROLE_DIMENSION = "dimension"
ROLE_UNKNOWN = "unknown"
Role = str
TableKey = tuple[str, str]


@dataclass(frozen=True)
class GraphColumn:
    name: str
    data_type: str
    comment: str = ""


@dataclass(frozen=True)
class GraphTable:
    schema_name: str
    table_name: str
    comment: str = ""
    columns: tuple[GraphColumn, ...] = ()
    primary_key: tuple[str, ...] = ()
    role: Role = ROLE_UNKNOWN

    @property
    def key(self) -> TableKey:
        return self.schema_name, self.table_name

    def column_names(self) -> set[str]:
        return {c.name for c in self.columns}


@dataclass(frozen=True)
class GraphForeignKey:
    source_schema: str
    source_table: str
    source_columns: tuple[str, ...]
    target_schema: str
    target_table: str
    target_columns: tuple[str, ...]

    @property
    def source_key(self) -> TableKey:
        return self.source_schema, self.source_table

    @property
    def target_key(self) -> TableKey:
        return self.target_schema, self.target_table


@dataclass(frozen=True)
class SchemaGraph:
    tables: tuple[GraphTable, ...]
    foreign_keys: tuple[GraphForeignKey, ...]
    complete: bool = True
    # 全图已知表键(控制面下发子图时携带):区分「未召回的已知表」与「库中不存在」
    known_tables: tuple[TableKey, ...] = ()

    def table(self, key: TableKey) -> GraphTable | None:
        for table in self.tables:
            if table.key == key:
                return table
        return None

    def knows(self, key: TableKey) -> bool:
        return key in self.known_tables

    def outgoing(self, key: TableKey) -> list[GraphForeignKey]:
        return [fk for fk in self.foreign_keys if fk.source_key == key]

    def project(self, keys: Sequence[TableKey], *, include_outgoing: bool = False) -> SchemaGraph:
        """按给定表键取子图;include_outgoing 保留指向图外的外键提示行。"""
        wanted = set(keys)
        tables = tuple(t for t in self.tables if t.key in wanted)
        present = {t.key for t in tables}
        fks = tuple(
            fk
            for fk in self.foreign_keys
            if fk.source_key in present and (include_outgoing or fk.target_key in present)
        )
        # 投影不能抹掉全图已知表:子图外但在全图中的表属“未召回”,不是图外,
        # 否则语义预检会把合法 SQL 误拒。
        known = tuple(dict.fromkeys((*self.known_tables, *(table.key for table in self.tables))))
        return SchemaGraph(
            tables=tables,
            foreign_keys=fks,
            complete=self.complete and present == wanted,
            known_tables=known,
        )

    def to_dict(self) -> dict[str, object]:
        """回写 LangGraph state 的可序列化形态(检查点/事件边界不传自定义对象)。"""
        return {
            "tables": [
                {
                    "schema_name": t.schema_name,
                    "table_name": t.table_name,
                    "comment": t.comment,
                    "columns": [
                        {"name": c.name, "data_type": c.data_type, "comment": c.comment}
                        for c in t.columns
                    ],
                    "primary_key": list(t.primary_key),
                    "role": t.role,
                }
                for t in self.tables
            ],
            "foreign_keys": [
                {
                    "source_schema": fk.source_schema,
                    "source_table": fk.source_table,
                    "source_columns": list(fk.source_columns),
                    "target_schema": fk.target_schema,
                    "target_table": fk.target_table,
                    "target_columns": list(fk.target_columns),
                }
                for fk in self.foreign_keys
            ],
            "complete": self.complete,
            "known_tables": [f"{schema}.{table}" for schema, table in self.known_tables],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> SchemaGraph:
        tables_raw = _list_of_maps(data.get("tables"))
        fks_raw = _list_of_maps(data.get("foreign_keys"))
        return cls(
            tables=tuple(
                GraphTable(
                    schema_name=str(t.get("schema_name") or ""),
                    table_name=str(t.get("table_name") or ""),
                    comment=str(t.get("comment") or ""),
                    columns=tuple(
                        GraphColumn(
                            name=str(c.get("name") or ""),
                            data_type=str(c.get("data_type") or ""),
                            comment=str(c.get("comment") or ""),
                        )
                        for c in _list_of_maps(t.get("columns"))
                    ),
                    primary_key=tuple(_str_list(t.get("primary_key"))),
                    role=_role_of(str(t.get("role") or "")),
                )
                for t in tables_raw
            ),
            foreign_keys=tuple(
                GraphForeignKey(
                    source_schema=str(f.get("source_schema") or ""),
                    source_table=str(f.get("source_table") or ""),
                    source_columns=tuple(_str_list(f.get("source_columns"))),
                    target_schema=str(f.get("target_schema") or ""),
                    target_table=str(f.get("target_table") or ""),
                    target_columns=tuple(_str_list(f.get("target_columns"))),
                )
                for f in fks_raw
            ),
            complete=bool(data.get("complete", True)),
            known_tables=_table_keys(_str_list(data.get("known_tables"))),
        )


def _table_keys(values: Sequence[str]) -> tuple[TableKey, ...]:
    """解析「schema.table」形态的表键;畸形项丢弃。"""
    out: list[TableKey] = []
    for value in values:
        schema, sep, table = value.partition(".")
        if sep and schema and table:
            out.append((schema, table))
    return tuple(out)


def _list_of_maps(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [
        cast("dict[str, object]", x) for x in cast("list[object]", value) if isinstance(x, dict)
    ]


def _str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(x) for x in cast("list[object]", value) if str(x)]


def _role_of(value: str) -> Role:
    return value if value in (ROLE_EVENT, ROLE_AMOUNT, ROLE_DIMENSION) else ROLE_UNKNOWN


def state_graph(raw: object) -> SchemaGraph | None:
    """从 state 的原始字典还原图;畸形按缺失处理。"""
    if not isinstance(raw, dict):
        return None
    try:
        return SchemaGraph.from_dict(cast("dict[str, object]", raw))
    except (TypeError, ValueError):
        return None


def column_comments(graph: SchemaGraph) -> dict[str, str]:
    """按列名汇总列注释;同名冲突保留首个非空注释。"""
    labels: dict[str, str] = {}
    for table in graph.tables:
        for column in table.columns:
            if column.comment and column.name not in labels:
                labels[column.name] = column.comment
    return labels


def format_prompt_hint(graph: SchemaGraph) -> str:
    """生成提示的结构事实段;图空返回空串(旧路径零变化)。"""
    lines: list[str] = []
    for table in graph.tables:
        facts = [f"{table.schema_name}.{table.table_name}"]
        if table.role != ROLE_UNKNOWN:
            facts.append(f"角色:{table.role}")
        if table.primary_key:
            facts.append("主键:" + ",".join(table.primary_key))
        lines.append("；".join(facts))
        lines.extend(
            f"  外键 {','.join(fk.source_columns)} -> "
            f"{fk.target_schema}.{fk.target_table}({','.join(fk.target_columns)})"
            for fk in graph.outgoing(table.key)
        )
    return "\n".join(lines)


_HINT_TABLE_RE = re.compile(r"^([A-Za-z_]\w*)\.([A-Za-z_]\w*)\(")


def schema_hint_keys(schema_hint: str) -> set[TableKey]:
    """从提示词表头行取 schema.table 键,供提示/校验子图过滤。"""
    return {
        (match.group(1), match.group(2))
        for line in schema_hint.splitlines()
        if (match := _HINT_TABLE_RE.match(line.strip()))
    }


def graph_for_prompt(
    graph: SchemaGraph, schema_hint: str, *, include_outgoing: bool = True
) -> SchemaGraph:
    """只把 schema_hint 提到的表注入提示;完整图留给语义预检。"""
    keys = schema_hint_keys(schema_hint)
    if not keys:
        return SchemaGraph(
            tables=(),
            foreign_keys=(),
            complete=graph.complete,
            known_tables=graph.known_tables,
        )
    return graph.project(tuple(keys), include_outgoing=include_outgoing)


def path_tables(path: Sequence[GraphForeignKey]) -> set[TableKey]:
    out: set[TableKey] = set()
    for fk in path:
        out.add(fk.source_key)
        out.add(fk.target_key)
    return out


def paths_between(
    graph: SchemaGraph, start: TableKey, target: TableKey, *, max_depth: int = 3
) -> list[tuple[GraphForeignKey, ...]]:
    """枚举有界简单外键路径(最多 3 跳);用于归属路径的唯一性判定。"""
    out: list[tuple[GraphForeignKey, ...]] = []
    stack: list[tuple[TableKey, tuple[GraphForeignKey, ...]]] = [(start, ())]
    while stack:
        node, path = stack.pop()
        if len(path) >= max_depth:
            continue
        for fk in sorted(
            graph.outgoing(node),
            key=lambda x: (x.target_key, x.source_columns, x.target_columns),
        ):
            nxt = fk.target_key
            if nxt in {start, *(f.source_key for f in path), *(f.target_key for f in path)}:
                continue
            next_path = (*path, fk)
            if nxt == target:
                out.append(next_path)
            else:
                stack.append((nxt, next_path))
    return out


def has_reciprocal_edge(graph: SchemaGraph, path: Sequence[GraphForeignKey]) -> bool:
    """路径中任一边存在反向外键(组织/管理环)即视为更强的归属证据。"""
    edges = {(fk.source_key, fk.target_key) for fk in graph.foreign_keys}
    return any((fk.target_key, fk.source_key) in edges for fk in path)


def canonical_path(
    graph: SchemaGraph, start: TableKey, target: TableKey, *, max_depth: int = 3
) -> tuple[GraphForeignKey, ...] | None:
    """唯一可判定的归属路径:只在最短路径里选,其中唯一带反向外键的优先,否则须恰好一条。

    更长的路径不参与:绕远路到达的维度不该因为途中有个管理环,就被当成默认归属。"""
    paths = paths_between(graph, start, target, max_depth=max_depth)
    if not paths:
        return None
    shortest = min(len(path) for path in paths)
    paths = [path for path in paths if len(path) == shortest]
    reciprocal = [path for path in paths if has_reciprocal_edge(graph, path)]
    if len(reciprocal) == 1:
        return reciprocal[0]
    return paths[0] if len(paths) == 1 else None


def mentioned_in_question(question: str, table: object) -> bool:
    """问句是否直接点名表名或表说明(归属规则据此放行合法维度)。

    放在 schemagraph 单源:sqlquery/sqlprecheck/sqlsemantic 都要用,且本模块
    不依赖它们,顶层互引不会成环。"""
    text = question.lower()
    for attr in ("table_name", "comment"):
        value = str(getattr(table, attr, "") or "").strip().lower()
        if len(value) >= 2 and value in text:
            return True
    return False


__all__ = [
    "ROLE_AMOUNT",
    "ROLE_DIMENSION",
    "ROLE_EVENT",
    "ROLE_UNKNOWN",
    "GraphColumn",
    "GraphForeignKey",
    "GraphTable",
    "SchemaGraph",
    "canonical_path",
    "column_comments",
    "format_prompt_hint",
    "graph_for_prompt",
    "has_reciprocal_edge",
    "mentioned_in_question",
    "path_tables",
    "paths_between",
    "schema_hint_keys",
    "state_graph",
]

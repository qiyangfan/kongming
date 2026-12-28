"""执行前确定性 SQL 语义校验:只读 AST、结构化图与问句,不调用模型。

规则只处理结构上可证明的违规;图不完整或角色/路径不确定时不做猜测性拒绝。
输出违规类别与定向修正指令,交由 selfheal 喂回生成,耗尽后 fail-closed。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from kongming_agent.schemagraph import (
    ROLE_AMOUNT,
    ROLE_DIMENSION,
    ROLE_EVENT,
    ROLE_UNKNOWN,
    GraphForeignKey,
    GraphTable,
    SchemaGraph,
    TableKey,
    canonical_path,
    path_tables,
)
from kongming_agent.sqlbridge import bridge_join_only_links_base
from kongming_agent.sqlprecheck import (
    CATEGORY_JOIN_KEY,
    CATEGORY_RANKING,
    CATEGORY_SORT_KEYS,
    join_key_violations,
    mentioned_in_question,
    ranking_violations,
    sort_key_violations,
)
from kongming_agent.sqlquery import (
    column_key,
    column_used,
    count_arg,
    has_opaque_source,
    is_real_table,
    local_tables,
    names_table,
    resolve_column,
    source_table,
    table_key,
    table_label,
    table_refs,
    unqualified_key,
)
from kongming_agent.sqltimebasis import temporal_column, time_basis_hint

CATEGORY_TABLE = "TABLE_NOT_IN_GRAPH"
CATEGORY_COLUMN = "COLUMN_NOT_IN_GRAPH"
CATEGORY_AMOUNT_COUNT = "AMOUNT_TABLE_COUNT"
CATEGORY_FANOUT = "EVENT_COUNT_FANOUT"
CATEGORY_AMOUNT_TIME = "AMOUNT_TIME_FOR_EVENT"
CATEGORY_ATTRIBUTION = "ATTRIBUTION_BYPASS"
CATEGORY_BRIDGE_JOIN = "BRIDGE_JOIN_LOSS"

_CJK = re.compile(r"[\u4e00-\u9fff]")

_GUIDANCE = {
    CATEGORY_TABLE: "只使用结构化图中存在的表",
    CATEGORY_COLUMN: "只使用对应表中存在的列,核对拼写",
    CATEGORY_AMOUNT_COUNT: "笔数/次数回到事件角色表计数,金额只在金额表聚合",
    CATEGORY_FANOUT: "按事件主键 COUNT(DISTINCT 主键) 或先子查询预聚合后再计数",
    CATEGORY_AMOUNT_TIME: "按问句要求使用事件表的发生时间列分组",
    CATEGORY_ATTRIBUTION: "沿事件表自身的归属外键路径关联员工/门店等维度",
    CATEGORY_BRIDGE_JOIN: (
        "基表到目标维度有直接外键路径时不要经另一事件/金额表内连接桥接;"
        "直接关联基表外键;确需保留无匹配行时用 LEFT JOIN 并披露空维度"
    ),
    CATEGORY_JOIN_KEY: (
        "JOIN 两侧必须是同一业务键(同名列或已知关系中的键);"
        "先关联承载该键的实体表,再取字典/翻译表的名称或描述列"
    ),
    CATEGORY_SORT_KEYS: "问句点名的多个排序键必须全部写入 ORDER BY,顺序与问句一致",
    CATEGORY_RANKING: "问句含排名条件时先用 ORDER BY + LIMIT 取排名集合,再关联维度",
}


def category_guidance(category: str) -> str:
    """类别修正指令单源访问器(selfheal 喂回等消费方不得再写第二份文案)。"""
    return _GUIDANCE.get(category, "")


@dataclass(frozen=True)
class Violation:
    category: str
    detail: str
    guidance: str


@dataclass(frozen=True)
class SemanticGuardResult:
    passed: bool
    violations: tuple[Violation, ...] = ()

    @property
    def categories(self) -> list[str]:
        return list(dict.fromkeys(v.category for v in self.violations))

    def render_reason(self) -> str:
        parts = [f"语义预检未过（{', '.join(self.categories)}）"]
        parts.extend(f"- {v.detail}；修正：{v.guidance}" for v in self.violations)
        return "\n".join(parts)


@dataclass
class _QueryFacts:
    expression: Any
    graph: SchemaGraph
    aliases: dict[str, TableKey | None]
    tables: set[TableKey]
    projection_aliases: set[str]
    violations: list[Violation] = field(default_factory=list[Violation])

    def add(self, category: str, detail: str, guidance: str | None = None) -> None:
        item = Violation(
            category=category,
            detail=detail,
            guidance=guidance if guidance else _GUIDANCE[category],
        )
        if item not in self.violations:
            self.violations.append(item)


def validate_semantics(sql: str, graph: SchemaGraph, question: str) -> SemanticGuardResult:
    """执行前语义校验入口;解析失败交给既有 sqlguard,重复解析错误不重复报。"""
    facts = parsed(sql, graph)
    if facts is None:
        return SemanticGuardResult(passed=True)
    _check_graph_scope(facts)
    counts = _check_counts(facts, question)
    _check_amount_time(facts, question)
    _check_attribution(facts, question, counts=counts)
    for category, detail in (
        *join_key_violations(facts),
        *sort_key_violations(facts, question),
        *ranking_violations(facts, question),
    ):
        facts.add(category, detail)
    return SemanticGuardResult(passed=not facts.violations, violations=tuple(facts.violations))


def validate_bridge_joins(sql: str, graph: SchemaGraph, question: str = "") -> SemanticGuardResult:
    """独立桥接丢行预检:需要完整外键图,不与会把金额表当非事件的规则混用。"""
    facts = parsed(sql, graph)
    if facts is None:
        return SemanticGuardResult(passed=True)
    _check_bridge_joins(facts, question)
    return SemanticGuardResult(passed=not facts.violations, violations=tuple(facts.violations))


def repair_event_count_fanout(sql: str, graph: SchemaGraph) -> str | None:
    """把可确定的非去重事件主键计数改为 COUNT(DISTINCT 主键)。

    只在事件表主键单列、计数参数恰为该主键、且同一 SELECT 关联了可能一对多
    的表时改写;COUNT(*) 或多事件表等无法唯一确定主键的形态仍交给自愈。
    返回改写后的 SQL;没有可安全改写处返回 None。
    """
    facts = parsed(sql, graph)
    if facts is None:
        return None
    changed = False
    counts = list(facts.expression.find_all(exp.Count))
    for count in counts:
        select = count.find_ancestor(exp.Select)
        if select is None:
            continue
        local = local_tables(select, facts.aliases)
        if not local:
            continue
        target, distinct = _count_target(facts, count, local)
        if target is None or distinct:
            continue
        table = facts.graph.table(target)
        if (
            table is None
            or table.role != ROLE_EVENT
            or len(table.primary_key) != 1
            or not _has_incoming_fanout(facts, target, local)
        ):
            continue
        arg, _distinct = count_arg(count)
        if not isinstance(arg, exp.Column) or arg.name != table.primary_key[0]:
            continue
        count.set("this", exp.Distinct(expressions=[arg.copy()]))
        changed = True
    if not changed:
        return None
    return str(facts.expression.sql(dialect="postgres"))


def parsed(sql: str, graph: SchemaGraph) -> _QueryFacts | None:
    """图不完整或 SQL 解析失败时不作判定与改写。"""
    if not graph.complete or not graph.tables:
        return None
    try:
        expression = sqlglot.parse_one(sql, dialect="postgres")
    except SqlglotError:
        return None
    return _query_facts(expression, graph)


def _query_facts(expression: Any, graph: SchemaGraph) -> _QueryFacts:
    aliases, tables = table_refs(expression, graph)
    return _QueryFacts(
        expression=expression,
        graph=graph,
        aliases=aliases,
        tables=tables,
        projection_aliases={str(a.alias) for a in expression.find_all(exp.Alias) if a.alias},
    )


def _check_graph_scope(facts: _QueryFacts) -> None:
    if not facts.graph.complete:
        return
    _check_unknown_tables(facts)
    _check_columns(facts)


def _check_unknown_tables(facts: _QueryFacts) -> None:
    cte_names = {cte.alias_or_name for cte in facts.expression.find_all(exp.CTE)}
    for table in facts.expression.find_all(exp.Table):
        if not is_real_table(table):
            continue
        if not table.db and table.name in cte_names:
            continue
        schema = str(table.db or "")
        if schema:
            # 下发的是召回子图:子图外但全图已知的表属「未召回」,不是图外
            known = facts.graph.table((schema, table.name)) is not None or facts.graph.knows(
                (schema, table.name)
            )
        else:
            # 同名表跨 schema 时未限定名由 search_path 解析;图里存
            # 在该名字但无法唯一落表,属于歧义而非图外,不能硬拒。
            known = any(t.table_name == table.name for t in facts.graph.tables) or any(
                name == table.name for _, name in facts.graph.known_tables
            )
        if not known:
            facts.add(CATEGORY_TABLE, f"表 {table.sql()} 不在数据源的已知表中")


def _check_columns(facts: _QueryFacts) -> None:
    for column in facts.expression.find_all(exp.Column):
        if column.table:
            _check_qualified_column(facts, column)
        elif column.name not in facts.projection_aliases:
            _check_unqualified_column(facts, column)


def _check_qualified_column(facts: _QueryFacts, column: exp.Column) -> None:
    key = facts.aliases.get(column.table)
    if key is None:
        return
    table = facts.graph.table(key)
    if table is not None and column.name not in table.column_names():
        facts.add(
            CATEGORY_COLUMN,
            f"列 {column.table}.{column.name} 不在表 {key[0]}.{key[1]} 中",
        )


def _check_unqualified_column(facts: _QueryFacts, column: exp.Column) -> None:
    select = column.find_ancestor(exp.Select)
    if select is not None and has_opaque_source(select, facts.aliases):
        return
    local = local_tables(select, facts.aliases) if select is not None else facts.tables
    if local and not any(
        (table := facts.graph.table(key)) is not None and column.name in table.column_names()
        for key in local
    ):
        facts.add(CATEGORY_COLUMN, f"列 {column.name} 不在当前查询的图中表内")


def _count_target(
    facts: _QueryFacts, count: exp.Count, local: set[TableKey]
) -> tuple[TableKey | None, bool]:
    select = count.find_ancestor(exp.Select)
    if select is None:
        return None, False
    arg, distinct = count_arg(count)
    if isinstance(arg, exp.Column):
        if arg.table:
            target = column_key(arg, facts.aliases)
        elif has_opaque_source(select, facts.aliases):
            target = None
        else:
            target = unqualified_key(facts, arg.name, local)
        return (target, distinct) if target in local else (None, distinct)
    source = source_table(select.args.get("from_"))
    if source is None:
        return None, distinct  # 子查询/CTE 出数:不把外层计数归到某张明细表
    return table_key(source, facts.aliases), distinct


def _has_fk_to(facts: _QueryFacts, source: TableKey, target: TableKey) -> bool:
    return any(
        fk.source_key == source and fk.target_key == target for fk in facts.graph.foreign_keys
    )


def _has_incoming_fanout(facts: _QueryFacts, target: TableKey, local: set[TableKey]) -> bool:
    """当前 SELECT 是否有其他表经外键指向 target(可能一对多)。"""
    return any(key != target and _has_fk_to(facts, key, target) for key in local)


def _check_counts(facts: _QueryFacts, question: str) -> dict[TableKey, int]:
    """返回被计数的事件表次数(归属规则据此判定是否在统计事件)。"""
    event_counts: dict[TableKey, int] = {}
    for count in facts.expression.find_all(exp.Count):
        select = count.find_ancestor(exp.Select)
        if select is None:
            continue
        local = local_tables(select, facts.aliases)
        if not local:
            continue
        target, distinct = _count_target(facts, count, local)
        if target is None:
            continue
        table = facts.graph.table(target)
        if table is None:
            continue
        if table.role == ROLE_AMOUNT and not _select_has_event_count(facts, select):
            _record_amount_count(facts, table, local, question)
        if table.role != ROLE_EVENT:
            continue
        event_counts[target] = event_counts.get(target, 0) + 1
        if not distinct:
            _record_fanout(facts, table, target, local)
    return event_counts


def _select_has_event_count(facts: _QueryFacts, select: exp.Select) -> bool:
    """同一 SELECT 已显式统计事件表时,并行的金额表计数视为口径内的支付笔数。"""
    for other in facts.expression.find_all(exp.Count):
        if other.find_ancestor(exp.Select) is not select:
            continue
        local = local_tables(select, facts.aliases)
        target, _distinct = _count_target(facts, other, local)
        table = facts.graph.table(target) if target is not None else None
        if table is not None and table.role == ROLE_EVENT:
            return True
    return False


def _record_amount_count(
    facts: _QueryFacts, table: GraphTable, local: set[TableKey], question: str
) -> None:
    events = [
        key
        for key in sorted(local)
        if (t := facts.graph.table(key)) is not None and t.role == ROLE_EVENT
    ]
    if not events:
        _amount_only_count(facts, table, question)
        return
    event_table = facts.graph.table(events[0])
    event_label = f"{events[0][0]}.{events[0][1]}"
    pk = event_table.primary_key[0] if event_table and event_table.primary_key else "主键"
    facts.add(
        CATEGORY_AMOUNT_COUNT,
        f"按金额表 {table.schema_name}.{table.table_name} 计数冒充事件笔数(事件表 {event_label})",
        guidance=f"笔数按事件表 {event_label} 计数(COUNT(DISTINCT {pk}))；金额只在金额表聚合",
    )


def _amount_only_count(facts: _QueryFacts, table: GraphTable, question: str) -> None:
    """本层没有事件表:问句点名了与金额表相连的事件、又没说是在数金额表的行,
    按金额表计数同样是在冒充事件笔数(把支付笔数当成租赁笔数)。"""
    if _names_row_count(question, table):
        return  # 「支付笔数」「支付次数」:本来就是在数金额表的行
    event = _named_event(facts, table, question)
    if event is None:
        return
    pk = event.primary_key[0] if event.primary_key else "主键"
    event_label = f"{event.schema_name}.{event.table_name}"
    facts.add(
        CATEGORY_AMOUNT_COUNT,
        f"按金额表 {table.schema_name}.{table.table_name} 计数冒充事件笔数"
        f"(问的是 {event_label} 的笔数,查询里没有事件表)",
        guidance=(
            f"笔数从事件表 {event_label} 出发计数(COUNT(DISTINCT {pk}));"
            f"金额经事件主键关联金额表后再聚合"
        ),
    )


def _names_row_count(question: str, table: GraphTable) -> bool:
    """问句是否在数这张表的行:「说明 + 笔数/次数」一类写法。"""
    label = table_label(table)
    prefixes = {label, label[:2]} if _CJK.match(label[:2]) else {label}
    return any(
        prefix + gap + word in question
        for prefix in prefixes
        if len(prefix) >= 2
        for gap in ("", "的")
        for word in ("笔数", "次数", "条数", "数量", "个数", "行数", "记录数")
    )


def _named_event(facts: _QueryFacts, table: GraphTable, question: str) -> GraphTable | None:
    """问句点名的、与这张金额表相连的事件表。"""
    for fk in facts.graph.outgoing(table.key):
        event = facts.graph.table(fk.target_key)
        if (
            event is not None
            and event.role == ROLE_EVENT
            and names_table(facts.graph, question, event)
        ):
            return event
    return None


def _record_fanout(
    facts: _QueryFacts, table: GraphTable, target: TableKey, local: set[TableKey]
) -> None:
    for key in sorted(local):
        if key != target and _has_fk_to(facts, key, target):
            facts.add(
                CATEGORY_FANOUT,
                f"计数事件表 {table.schema_name}.{table.table_name} 时关联了可能一对多的 "
                f"{key[0]}.{key[1]} 且未去重",
            )
            return


def _check_amount_time(facts: _QueryFacts, question: str) -> None:
    # 问句明确按金额表时间分组时,金额表时间列就是正确口径;不能按事件表存在就硬拒
    if time_basis_hint(question, facts.graph) == "amount":
        return
    for select in facts.expression.find_all(exp.Select):
        local = local_tables(select, facts.aliases)
        group = select.args.get("group")
        if not local or group is None:
            continue
        for column in _group_columns(select, group):
            table = _grouped_amount_table(facts, select, column, local)
            if table is not None and _record_amount_time(
                facts, table, column.name, local, question
            ):
                return


def _grouped_amount_table(
    facts: _QueryFacts, select: exp.Select, column: exp.Column, local: set[TableKey]
) -> GraphTable | None:
    """分组列若是某金额表的时间列,返回该表;来源不可解析的列返回 None。"""
    if column.table:
        key = column_key(column, facts.aliases)
    elif has_opaque_source(select, facts.aliases):
        return None
    else:
        key = unqualified_key(facts, column.name, local)
    table = facts.graph.table(key) if key is not None else None
    if table is None or table.role != ROLE_AMOUNT or not temporal_column(table, column.name):
        return None
    return table


def _record_amount_time(
    facts: _QueryFacts, table: GraphTable, column: str, local: set[TableKey], question: str
) -> bool:
    """按金额表时间列分组而问句要的是事件时间时记一条违规,返回是否命中。"""
    has_event = any((t := facts.graph.table(k)) is not None and t.role == ROLE_EVENT for k in local)
    if has_event:
        facts.add(
            CATEGORY_AMOUNT_TIME,
            f"按金额表 {table.schema_name}.{table.table_name} 的时间列 {column} 分组冒充事件时间",
            guidance=_amount_time_guidance(facts, local),
        )
        return True
    # 查询里没有事件表:问句点名了相连事件的发生时间(按租赁月份),
    # 却按金额表的时间分组,同样是在冒充事件时间
    event = _named_event(facts, table, question)
    if event is None:
        return False
    event_label = f"{event.schema_name}.{event.table_name}"
    facts.add(
        CATEGORY_AMOUNT_TIME,
        f"按金额表 {table.schema_name}.{table.table_name} 的时间列 {column} "
        f"分组冒充事件 {event_label} 的时间(查询里没有事件表)",
        guidance=f"从事件表 {event_label} 出发按其发生时间列分组;金额经事件主键关联金额表后再聚合",
    )
    return True


def _amount_time_guidance(facts: _QueryFacts, local: set[TableKey]) -> str:
    """列出事件表可用的发生时间列,让自愈指令可直接执行而非泛泛改写。"""
    columns: list[str] = []
    for key in sorted(local):
        table = facts.graph.table(key)
        if table is None or table.role != ROLE_EVENT:
            continue
        columns.extend(
            f"{table.schema_name}.{table.table_name}.{column.name}"
            for column in table.columns
            if temporal_column(table, column.name)
        )
    if not columns:
        return _GUIDANCE[CATEGORY_AMOUNT_TIME]
    return f"按问句要求改用事件表的发生时间列分组: {'、'.join(columns)}"


def _group_columns(select: exp.Select, group: object) -> list[exp.Column]:
    """GROUP BY 的列引用;数字序号先解析到投影表达式(1=首列)。"""
    expressions = cast("list[Any]", getattr(group, "expressions", []) or [])
    projections = list(select.expressions)
    out: list[exp.Column] = []
    for item in expressions:
        if isinstance(item, exp.Literal) and item.is_int:
            index = int(item.name) - 1
            if 0 <= index < len(projections):
                out.extend(projections[index].find_all(exp.Column))
            continue
        out.extend(item.find_all(exp.Column))
    return out


@dataclass(frozen=True)
class Detour:
    """归属绕行的结构事实:主体表经绕行表取目标维度,默认归属路径另有所在。"""

    subject: TableKey
    other: TableKey
    target: TableKey
    canonical: tuple[GraphForeignKey, ...]


def _check_attribution(facts: _QueryFacts, question: str, *, counts: dict[TableKey, int]) -> None:
    has_group = any(select.args.get("group") for select in facts.expression.find_all(exp.Select))
    if not counts and not has_group:
        return
    subjects = sorted(_attribution_subjects(facts))
    for subject in subjects:
        for detour in _subject_detours(facts, question, subject, subjects):
            facts.add(
                CATEGORY_ATTRIBUTION,
                f"统计 {detour.subject[0]}.{detour.subject[1]} 时经 "
                f"{detour.other[0]}.{detour.other[1]} 取维度 {detour.target[0]}.{detour.target[1]},"
                "绕过了事件表自身外键路径",
                # 写成可直接照抄的连接条件:只说「沿自身归属路径」时,模型会在
                # 库存归属与经租赁单的员工之间来回,始终走不到正确的路径
                guidance=_join_guidance(facts.graph, detour.canonical, detour.target, detour.other),
            )


def _subject_detours(
    facts: _QueryFacts, question: str, subject: TableKey, subjects: list[TableKey]
) -> list[Detour]:
    """主体表到某维度有唯一可判定的默认归属路径、且没有主体表走它时,路径外的取法都是绕行。"""
    out: list[Detour] = []
    for other in sorted(facts.tables):
        other_table = facts.graph.table(other)
        if (
            other == subject
            or other_table is None
            or mentioned_in_question(question, other_table)
            # 角色未知的关联表可能是桥也可能是绕行,证据不足不做猜测性拒绝
            or other_table.role == ROLE_UNKNOWN
        ):
            continue
        for fk in facts.graph.outgoing(other):
            target = fk.target_key
            target_table = facts.graph.table(target)
            if target_table is None or target_table.role != ROLE_DIMENSION:
                continue
            canonical = canonical_path(facts.graph, subject, target, max_depth=3)
            if canonical is None or other in path_tables(canonical):
                continue  # 默认路径无法唯一确定,或本就是从这条路径上取的维度
            if not column_used(facts, other, fk.source_columns):
                continue
            if any(_path_joined(facts, path) for path in _subject_paths(facts, subjects, target)):
                # 已有主体表按自己的默认归属路径连到该维度:归属成立,别的表再连过去
                # 不是为了归属(影片-分类关联桥同时连着影片与分类,不是绕开事件归属取维度)
                continue
            out.append(Detour(subject, other, target, canonical))
    return out


def _subject_paths(
    facts: _QueryFacts, subjects: list[TableKey], target: TableKey
) -> list[tuple[GraphForeignKey, ...]]:
    return [
        path
        for path in (canonical_path(facts.graph, key, target, max_depth=3) for key in subjects)
        if path
    ]


def _attribution_subjects(facts: _QueryFacts) -> set[TableKey]:
    """归属的判定起点:被计数或聚合的事件/金额表;没有聚合时退回全部事件表。

    问「租金收入按门店」时被汇总的是支付单,门店就该按支付单自己的归属算;
    只盯事件表会给出和桥接检查相反的修正方向,模型在两条规则之间来回。"""
    subjects: set[TableKey] = set()
    for aggregate in facts.expression.find_all(exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max):
        select = aggregate.find_ancestor(exp.Select)
        if select is None:
            continue
        local = local_tables(select, facts.aliases)
        keys = [
            resolve_column(facts, column, local) for column in aggregate.this.find_all(exp.Column)
        ]
        if isinstance(aggregate, exp.Count) and isinstance(aggregate.this, exp.Star):
            source = source_table(select.args.get("from_"))
            keys.append(table_key(source, facts.aliases) if source is not None else None)
        subjects.update(
            key
            for key in keys
            if key is not None and _role(facts.graph, key) in (ROLE_EVENT, ROLE_AMOUNT)
        )
    if subjects:
        return subjects
    return {key for key in facts.tables if _role(facts.graph, key) == ROLE_EVENT}


def _role(graph: SchemaGraph, key: TableKey) -> str | None:
    table = graph.table(key)
    return table.role if table is not None else None


def _join_guidance(
    graph: SchemaGraph, path: tuple[GraphForeignKey, ...], target: TableKey, other: TableKey
) -> str:
    joins = ", ".join(
        f"JOIN {edge.target_key[1]} ON "
        + " AND ".join(
            f"{edge.source_key[1]}.{source} = {edge.target_key[1]}.{peer}"
            for source, peer in zip(edge.source_columns, edge.target_columns, strict=False)
        )
        for edge in path
    )
    return f"改为 {joins}(表别名照旧);不要经 {other[1]} 取 {target[1]}"


def _path_joined(facts: _QueryFacts, path: tuple[GraphForeignKey, ...]) -> bool:
    return all(column_used(facts, edge.source_key, edge.source_columns) for edge in path)


def detours(facts: _QueryFacts, question: str) -> list[Detour]:
    subjects = sorted(_attribution_subjects(facts))
    return [
        detour
        for subject in subjects
        for detour in _subject_detours(facts, question, subject, subjects)
    ]


@dataclass(frozen=True)
class _BridgeJoin:
    """可确定会丢基表行的内连接桥:基表→桥→维度,但基表已有直连维度。"""

    select: exp.Select
    base_key: TableKey
    base_alias: str
    bridge_join: exp.Join
    bridge_key: TableKey
    target_key: TableKey
    direct_fk: GraphForeignKey


def join_is_inner(join: exp.Join) -> bool:
    """LEFT/FULL/RIGHT 不因缺失匹配丢基表行;CROSS 也不是这里的桥接形态。"""
    side = str(join.args.get("side") or "").upper()
    kind = str(join.args.get("kind") or "").upper()
    return side not in ("LEFT", "FULL", "RIGHT") and kind != "CROSS"


def _used_outside_joins(facts: _QueryFacts, key: TableKey) -> bool:
    """桥表是否被投影/过滤/分组/聚合使用;只出现在 JOIN 条件才是纯桥。"""
    for column in facts.expression.find_all(exp.Column):
        if facts.aliases.get(column.table) != key:
            continue
        if column.find_ancestor(exp.Join) is None:
            return True
    return False


def _used_in_join(facts: _QueryFacts, key: TableKey, names: Sequence[str]) -> bool:
    wanted = set(names)
    for column in facts.expression.find_all(exp.Column):
        if facts.aliases.get(column.table) != key or column.name not in wanted:
            continue
        if column.find_ancestor(exp.Join) is not None:
            return True
    return False


def _direct_fk(graph: SchemaGraph, source: TableKey, target: TableKey) -> GraphForeignKey | None:
    matches = [
        fk
        for fk in graph.foreign_keys
        if fk.source_key == source
        and fk.target_key == target
        and len(fk.source_columns) == len(fk.target_columns)
    ]
    return matches[0] if len(matches) == 1 else None


def _bridge_join_candidates(facts: _QueryFacts, question: str = "") -> list[_BridgeJoin]:
    """找出「内连接另一事件/金额表只为取维度」且基表已有直连路径的形态。

    只在桥表列不被投影/过滤/聚合使用、问句未点名桥表、基表对目标维度有
    唯一直接外键时成立;LEFT JOIN、桥表参与度量、多路径等证据不足场景跳过。
    """
    out: list[_BridgeJoin] = []
    for select in facts.expression.find_all(exp.Select):
        base_node = source_table(select.args.get("from_"))
        if base_node is None:
            continue
        base_key = table_key(base_node, facts.aliases)
        if base_key is None:
            continue
        base_table = facts.graph.table(base_key)
        if base_table is None or base_table.role not in (ROLE_EVENT, ROLE_AMOUNT):
            continue
        for join in cast("list[exp.Join]", select.args.get("joins") or []):
            candidate = _bridge_candidate_for_join(
                facts,
                select=select,
                base_key=base_key,
                base_alias=base_node.alias_or_name,
                join=join,
                question=question,
            )
            if candidate is not None:
                out.append(candidate)
    return out


def _bridge_candidate_for_join(
    facts: _QueryFacts,
    *,
    select: exp.Select,
    base_key: TableKey,
    base_alias: str,
    join: exp.Join,
    question: str,
) -> _BridgeJoin | None:
    """单个 JOIN 的桥接判定;不满足结构证据返回 None。"""
    bridge_node = source_table(join) if join_is_inner(join) else None
    if bridge_node is None:
        return None
    bridge_key = table_key(bridge_node, facts.aliases)
    if bridge_key is None or bridge_key == base_key:
        return None
    bridge_table = facts.graph.table(bridge_key)
    if bridge_table is None or bridge_table.role not in (ROLE_EVENT, ROLE_AMOUNT):
        return None
    if mentioned_in_question(question, bridge_table) or _used_outside_joins(facts, bridge_key):
        return None
    for fk in facts.graph.outgoing(bridge_key):
        target = facts.graph.table(fk.target_key)
        if target is None or target.role != ROLE_DIMENSION:
            continue
        if not _used_in_join(facts, bridge_key, fk.source_columns):
            continue
        direct = _direct_fk(facts.graph, base_key, fk.target_key)
        if direct is None:
            continue
        return _BridgeJoin(
            select=select,
            base_key=base_key,
            base_alias=base_alias,
            bridge_join=join,
            bridge_key=bridge_key,
            target_key=fk.target_key,
            direct_fk=direct,
        )
    return None


def _check_bridge_joins(facts: _QueryFacts, question: str = "") -> None:
    for candidate in _bridge_join_candidates(facts, question):
        facts.add(
            CATEGORY_BRIDGE_JOIN,
            f"基表 {candidate.base_key[0]}.{candidate.base_key[1]} 经 "
            f"{candidate.bridge_key[0]}.{candidate.bridge_key[1]} 内连接取维度 "
            f"{candidate.target_key[0]}.{candidate.target_key[1]},但基表已有直连路径;"
            "INNER JOIN 会丢掉桥表无匹配的基表行",
        )


def repair_bridge_join(sql: str, graph: SchemaGraph, question: str = "") -> str | None:
    """把「基表→事件/金额桥→维度」的内连接改成基表直连维度。

    仅处理单列直连外键、目标维度 join 条件引用了桥列、桥列不被投影/聚合使用的
    简单形态;其余返回 None 交给 selfheal,不猜改写。桥表只作连接用途时一并删除,
    仍要用来连别的维度时保留,只把目标维度改回基表直连。
    """
    facts = parsed(sql, graph)
    if facts is None:
        return None
    for candidate in _bridge_join_candidates(facts, question):
        if not bridge_join_only_links_base(
            graph=facts.graph,
            aliases=facts.aliases,
            base_key=candidate.base_key,
            bridge_key=candidate.bridge_key,
            bridge_join=candidate.bridge_join,
        ):
            continue
        select = candidate.select
        joins = cast("list[exp.Join]", select.args.get("joins") or [])
        target_join = _find_join_to(facts, joins, candidate.target_key)
        if target_join is None or not _rewire_join_on(facts, candidate, target_join):
            continue
        if _refs_bridge(facts, candidate.bridge_key, target_join):
            continue  # 目标连接还挂着桥表的其他条件:改不干净,交自愈
        if not _residual_bridge_refs(facts, candidate):
            # 桥表只作连接用途:一并删除
            select.set("joins", [join for join in joins if join is not candidate.bridge_join])
        # 桥表还要用来连别的维度时(经租赁单找影片分类)删不得:只把这张维度改回
        # 基表直连。这类形态交给模型改,它会在两种归属之间来回,走不到正解。
        return str(facts.expression.sql(dialect="postgres"))
    return None


def _refs_bridge(facts: _QueryFacts, bridge_key: TableKey, join: exp.Join) -> bool:
    """这条 JOIN 的连接条件是否还引用着桥表的列。"""
    on = join.args.get("on")
    return isinstance(on, exp.Expr) and any(
        facts.aliases.get(column.table) == bridge_key for column in on.find_all(exp.Column)
    )


def _find_join_to(
    facts: _QueryFacts, joins: Sequence[exp.Join], target: TableKey
) -> exp.Join | None:
    for join in joins:
        node = source_table(join)
        if node is not None and table_key(node, facts.aliases) == target:
            return join
    return None


def _rewire_join_on(facts: _QueryFacts, candidate: _BridgeJoin, target_join: exp.Join) -> bool:
    """把目标维度 join 条件里的桥列替换为基表直连外键列。"""
    on = target_join.args.get("on")
    if not isinstance(on, exp.Expr):
        return False
    mapping = dict(
        zip(
            candidate.direct_fk.target_columns,
            candidate.direct_fk.source_columns,
            strict=False,
        )
    )
    replaced = 0
    for eq in on.find_all(exp.EQ):
        for key, other in (("this", "expression"), ("expression", "this")):
            side = eq.args.get(key)
            peer = eq.args.get(other)
            if (
                isinstance(side, exp.Column)
                and facts.aliases.get(side.table) == candidate.bridge_key
                and isinstance(peer, exp.Column)
                and facts.aliases.get(peer.table) == candidate.target_key
                and side.name in mapping
            ):
                eq.set(key, exp.column(mapping[side.name], table=candidate.base_alias))
                replaced += 1
    return replaced > 0


def _residual_bridge_refs(facts: _QueryFacts, candidate: _BridgeJoin) -> bool:
    """桥列若在待删 JOIN 之外还有引用,删除桥 JOIN 会破坏 SQL。"""
    for column in facts.expression.find_all(exp.Column):
        if facts.aliases.get(column.table) != candidate.bridge_key:
            continue
        ancestor = column.find_ancestor(exp.Join)
        if ancestor is not candidate.bridge_join:
            return True
    return False

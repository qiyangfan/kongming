"""归属路径不唯一时的口径说明、放行判定与反问。

事实表(被计数或聚合的事件/金额表)可经多条外键路径关联到同一张维度表时,沿哪条
路径统计会改变结果。这里只读结构、SQL 与问句:

- 通过校验的 SQL:回答附一句口径说明,写明实际走了哪条路径、另有哪几条同样长的;
- 问句点名了 SQL 所走路径(即使只说了表说明的一部分,如「库存」):按问句口径
  放行,不算归属绕行;
- 归属绕行:绕行表只作连接用途时,把连接原地换成默认归属路径(确定性改写,
  改写结果仍须过全部预检);
- 归属绕行且自愈将耗尽:把候选路径列给用户选,不给通用失败。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from kongming_agent import sqlsemantic
from kongming_agent.schemagraph import (
    ROLE_AMOUNT,
    ROLE_DIMENSION,
    ROLE_EVENT,
    GraphForeignKey,
    GraphTable,
    SchemaGraph,
    TableKey,
    canonical_path,
    paths_between,
)
from kongming_agent.sqlquery import (
    Refs,
    TableRefs,
    column_label,
    column_used,
    join_edges,
    local_tables,
    names_table,
    resolve_column,
    source_table,
    table_key,
    table_label,
    table_refs,
)

MAX_HOPS = 3
NOTE_PREFIX = "口径说明"
_FACT_ROLES = (ROLE_EVENT, ROLE_AMOUNT)
type _Path = tuple[GraphForeignKey, ...]  # 事实表到维度表的一段段外键
type _Edge = frozenset[tuple[TableKey, str]]  # 一条连接边是一对「表 + 列」引用


@dataclass(frozen=True)
class _Ambiguity:
    """一处归属歧义:SQL 走了一条路径,另有同样长、首段外键不同的路径。"""

    fact: TableKey
    target: TableKey
    used: _Path
    alternatives: tuple[_Path, ...]
    subjects: frozenset[TableKey]


def attribution_notes(sql: str, graph: SchemaGraph, question: str) -> list[str]:
    """通过校验的 SQL 的口径说明;归属唯一或问句已点名路径时为空。"""
    refs = _refs(sql, graph)
    if refs is None:
        return []
    return [
        _note(graph, item)
        for item in _prune_nested(_ambiguities(refs, question))
        if not _path_named(graph, question, item, item.used)
    ]


def insight_items(notes: list[str]) -> list[dict[str, str]]:
    """口径说明作为回答条目的形态;type 取 quality(数据说明),不经模型复述。"""
    return [{"type": "quality", "text": note} for note in notes]


def named_route(sql: str, graph: SchemaGraph, question: str) -> bool:
    """问句是否点名了 SQL 实际采用的全部归属路径;点名时归属检查应放行。

    只点名了其中一条、另一条仍是绕行时不能整类放行,否则未点名的绕行会被
    一起放过;调用方按类别丢弃违规,必须要求全部歧义都由问句决定。"""
    refs = _refs(sql, graph)
    if refs is None:
        return False
    items = _ambiguities(refs, question)
    return bool(items) and all(_path_named(graph, question, item, item.used) for item in items)


def attribution_clarification(sql: str, graph: SchemaGraph, question: str) -> str | None:
    """归属绕行的反问:列出候选路径;SQL 走的是默认路径或问句已点名时不反问。"""
    refs = _refs(sql, graph)
    if refs is None:
        return None
    for item in _ambiguities(refs, question):
        default = canonical_path(graph, item.fact, item.target, max_depth=MAX_HOPS)
        if default is None or default[0] == item.used[0]:
            continue  # 走的就是默认归属路径,或默认路径本身无法确定
        if any(
            _path_named(graph, question, item, path) for path in (item.used, *item.alternatives)
        ):
            continue  # 归属已由问句决定
        # 默认归属路径排在候选最前并标明,用户不选时沿默认走
        rest = [path for path in item.alternatives if path[0] != default[0]]
        candidates = "、".join(
            f"「{_path_text(graph, path)}」{'（默认）' if index == 0 else ''}"
            for index, path in enumerate((default, *rest))
        )
        return (
            f"请确认「{_label(graph, item.target)}」的统计口径：按"
            f"「{_path_text(graph, item.used)}」统计，还是按{candidates}统计？"
        )
    return None


def _refs(sql: str, graph: SchemaGraph) -> Refs | None:
    """图不完整、为空或 SQL 解析失败时不作判定。"""
    if not graph.complete or not graph.tables:
        return None
    try:
        expression = sqlglot.parse_one(sql, dialect="postgres")
    except SqlglotError:
        return None
    aliases, tables = table_refs(expression, graph)
    return Refs(expression, graph, aliases, tables)


def _ambiguities(refs: Refs, question: str) -> list[_Ambiguity]:
    """全部归属歧义;同一主体表经同一条首段外键出发的,只保留一条。

    优先保留问句点名的维度(问门店就说明门店),其次保留离分歧点最近的——门店、门店的
    地址、地址的城市往往是同一个归属决定的层层延伸,逐个复述只是噪音。"""
    graph = refs.graph
    edges: set[_Edge] = set()
    for select in refs.expression.find_all(exp.Select):
        edges.update(join_edges(refs, select))
    items: list[_Ambiguity] = []
    subjects = _subjects(refs, edges)
    for fact in sorted(subjects):
        for target in sorted(_touched_dimensions(refs, fact)):
            item = _pair(refs, graph, fact, target, edges, frozenset(subjects))
            if item is not None:
                items.append(item)
    nearest: dict[tuple[TableKey, GraphForeignKey], tuple[tuple[bool, int], _Ambiguity]] = {}
    for item in items:
        key = (item.fact, item.used[0])
        named = graph.table(item.target)
        rank = (not names_table(graph, question, named) if named else True, len(item.used))
        if key not in nearest or rank < nearest[key][0]:
            nearest[key] = (rank, item)
    return [item for _rank, item in nearest.values()]


def _prune_nested(items: list[_Ambiguity]) -> list[_Ambiguity]:
    """一条说明的所用路径若以另一条的整条所用路径收尾,那个分歧已经包含在前一条里。

    反问时不能这样合并:被合并掉的那一条可能才是检查真正拦下的位置。"""
    return [
        item
        for item in items
        if not any(
            other is not item
            and len(other.used) > len(item.used)
            and other.used[-len(item.used) :] == item.used
            for other in items
        )
    ]


def _touched_dimensions(refs: Refs, fact: TableKey) -> set[TableKey]:
    """SQL 触及的维度表:直接关联的,或只引用了指向它的外键列的(按 st.store_id 分组)。"""
    graph = refs.graph
    touched = {key for key in refs.tables if key != fact and _role(graph, key) == ROLE_DIMENSION}
    touched.update(
        fk.target_key
        for fk in graph.foreign_keys
        if fk.source_key in refs.tables
        and _role(graph, fk.target_key) == ROLE_DIMENSION
        and column_used(refs, fk.source_key, fk.source_columns)
    )
    touched.discard(fact)
    return touched


def _pair(
    refs: Refs,
    graph: SchemaGraph,
    fact: TableKey,
    target: TableKey,
    edges: set[_Edge],
    subjects: frozenset[TableKey],
) -> _Ambiguity | None:
    """事实表到维度表:SQL 恰好经一条首段外键走到,且另有首段不同、不长于它的路径。

    更长的路径不算备选(「租赁单 → 员工」不会被「租赁单 → 客户 → 门店 → 员工」
    闹成歧义);比所用路径更短的别的走法才算——那说明本有更直接的归属没有采用。"""
    paths = paths_between(graph, fact, target, max_depth=MAX_HOPS)
    used = [path for path in paths if _path_used(refs, edges, path)]
    if len({path[0] for path in used}) != 1:
        return None  # 没走到这张维度表,或经多条首段外键都走到了:不是「只选了一条」
    taken = min(used, key=len)
    shortest: dict[GraphForeignKey, _Path] = {}
    for path in paths:
        if path[0] not in shortest or len(path) < len(shortest[path[0]]):
            shortest[path[0]] = path
    alternatives = tuple(
        path for first, path in shortest.items() if first != taken[0] and len(path) <= len(taken)
    )
    return _Ambiguity(fact, target, taken, alternatives, subjects) if alternatives else None


def _subjects(refs: Refs, edges: set[_Edge]) -> set[TableKey]:
    """归属的主体表:被计数或聚合的事件/金额表,以及查询从它出发继续关联出去的事件表。

    后者对应归属检查的判定对象(事件表经别的表取维度);只为筛选而关联进来、
    没有从它出发连接的表不算。"""
    subjects = _aggregated_tables(refs)
    outgoing = {
        key: {c for fk in refs.graph.outgoing(key) for c in fk.source_columns}
        for key in refs.tables
        if _role(refs.graph, key) == ROLE_EVENT
    }
    subjects.update(
        table for edge in edges for table, column in edge if column in outgoing.get(table, ())
    )
    return subjects


def _aggregated_tables(refs: Refs) -> set[TableKey]:
    """被计数或聚合的事件/金额表;只为筛选而关联的表不算。"""
    facts: set[TableKey] = set()
    for aggregate in refs.expression.find_all(exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max):
        select = aggregate.find_ancestor(exp.Select)
        if select is None:
            continue
        local = local_tables(select, refs.aliases)
        if not local:
            continue
        keys = [
            resolve_column(refs, column, local) for column in aggregate.this.find_all(exp.Column)
        ]
        if isinstance(aggregate, exp.Count) and isinstance(aggregate.this, exp.Star):
            source = source_table(select.args.get("from_"))
            keys.append(table_key(source, refs.aliases) if source is not None else None)
        facts.update(
            key for key in keys if key is not None and _role(refs.graph, key) in _FACT_ROLES
        )
    return facts


def _path_used(refs: Refs, edges: set[_Edge], path: _Path) -> bool:
    """中间每一段外键都有等值连接条件;最后一段关联了维度表,或只引用了该外键列。"""
    head, last = path[:-1], path[-1]
    if not all(_fk_in_edges(edges, fk) for fk in head):
        return False
    return _fk_in_edges(edges, last) or _projected(refs, last.source_key, last.source_columns)


def _projected(refs: Refs, key: TableKey, names: Sequence[str]) -> bool:
    """这些列是否出现在投影、分组或排序里;WHERE 里的筛选引用不算归属。"""
    wanted = set(names)
    for select in refs.expression.find_all(exp.Select):
        scopes = [*select.expressions, *getattr(select.args.get("group"), "expressions", [])]
        scopes.extend(getattr(select.args.get("order"), "expressions", []))
        local = local_tables(select, refs.aliases)
        for scope in scopes:
            for column in scope.find_all(exp.Column):
                if column.name in wanted and resolve_column(refs, column, local) == key:
                    return True
    return False


def _fk_in_edges(edges: set[_Edge], fk: GraphForeignKey) -> bool:
    return all(
        frozenset({(fk.source_key, source), (fk.target_key, target)}) in edges
        for source, target in zip(fk.source_columns, fk.target_columns, strict=True)
    )


def _path_named(graph: SchemaGraph, question: str, item: _Ambiguity, path: _Path) -> bool:
    """问句是否点名了这条路径的中间表;直接外键的路径看列说明。"""
    target = _label(graph, item.target)
    if len(path) == 1:
        table = graph.table(item.fact)
        if table is None:
            return False
        label = column_label(table, path[0].source_columns[0])
        return names_table(graph, question, _labeled(table, label), within=target)
    # 被汇总的事实表不算点名:问「租赁笔数」必然提到租赁单,那是在说统计对象,
    # 不是在替支付单挑选归属路径
    return any(
        names_table(graph, question, table, within=target)
        for key in (fk.target_key for fk in path[:-1])
        if key not in item.subjects and (table := graph.table(key)) is not None
    )


def _labeled(table: GraphTable, label: str) -> GraphTable:
    """把列说明临时当作表说明,复用「问句是否点名」的同一套判定。"""
    return replace(table, comment=label)


def _note(graph: SchemaGraph, item: _Ambiguity) -> str:
    target, fact = _label(graph, item.target), _label(graph, item.fact)
    others = "、".join(f"「{_route_label(graph, item, path)}」" for path in item.alternatives)
    return (
        f"{NOTE_PREFIX}：「{target}」按「{_path_text(graph, item.used)}」关联统计；"
        f"「{fact}」另可经{others}关联到「{target}」。"
    )


def _label(graph: SchemaGraph, key: TableKey) -> str:
    table = graph.table(key)
    return table_label(table) if table is not None else f"{key[0]}.{key[1]}"


def _path_text(graph: SchemaGraph, path: _Path) -> str:
    """路径的口语写法:「租赁单 → 员工 → 门店」;直接外键补列说明以区分多列外键。"""
    labels = [_label(graph, path[0].source_key), *(_label(graph, fk.target_key) for fk in path)]
    text = " → ".join(labels)
    if len(path) == 1:
        table = graph.table(path[0].source_key)
        column = column_label(table, path[0].source_columns[0]) if table is not None else ""
        text += f"（经{column}）"
    return text


def _route_label(graph: SchemaGraph, item: _Ambiguity, path: _Path) -> str:
    """候选路径在说明里的简称:经哪张中间表;直接外键用列说明。

    备选与所用路径经过同名的中间表时写全路径,否则「另可经『员工』」会和
    「租赁单 → 员工 → 门店」读起来自相矛盾。"""
    if len(path) != 1:
        used = {_label(graph, edge.target_key) for edge in item.used[:-1]}
        label = _label(graph, path[0].target_key)
        return _path_text(graph, path) if label in used else label
    table = graph.table(item.fact)
    return column_label(table, path[0].source_columns[0]) if table is not None else ""


def _role(graph: SchemaGraph, key: TableKey) -> str | None:
    table = graph.table(key)
    return table.role if table is not None else None


def repair_attribution_join(sql: str, graph: SchemaGraph, question: str = "") -> str | None:
    """把「主体表 → 绕行表 → 维度」的内连接改成主体表的默认归属路径。

    只改结构上确定的形态:绕行表只作连接用途、主体表直连绕行表、目标维度的连接
    条件只是一对列相等、两条都是内连接;其余返回 None 交给自愈。改写结果须由
    调用方过全部预检后才采纳。
    """
    facts = sqlsemantic.parsed(sql, graph)
    if facts is None:
        return None
    for detour in sqlsemantic.detours(facts, question):
        if _rewire_detour(facts, detour):
            return str(facts.expression.sql(dialect="postgres"))
    return None


def _only_alias(facts: TableRefs, key: TableKey) -> str | None:
    """这张表在查询里的唯一别名;同一张表出现多次时不猜。"""
    matches = [alias for alias, table in facts.aliases.items() if table == key]
    return matches[0] if len(matches) == 1 else None


def _joins_to(facts: TableRefs, joins: Sequence[exp.Join], key: TableKey) -> list[exp.Join]:
    return [
        join
        for join in joins
        if (node := source_table(join)) is not None and table_key(node, facts.aliases) == key
    ]


def _only_join(facts: TableRefs, key: TableKey) -> exp.Join | None:
    """直接连到这张表的那条 JOIN;没有或多条返回 None。"""
    joins = _joins_to(facts, list(facts.expression.find_all(exp.Join)), key)
    return joins[0] if len(joins) == 1 else None


def _pair_aliases(join: exp.Join) -> set[str] | None:
    """连接条件恰为「别名.列 = 别名.列」时返回两侧别名;带额外条件返回 None。"""
    on = join.args.get("on")
    sides = (on.this, on.expression) if isinstance(on, exp.EQ) else ()
    if not all(isinstance(side, exp.Column) for side in sides):
        return None
    return {side.table for side in cast("tuple[exp.Column, exp.Column]", sides)}


def _only_referenced_in(facts: TableRefs, alias: str, joins: tuple[exp.Join, ...]) -> bool:
    """别名只在这些 JOIN 的连接条件里被引用(投影/过滤/别的 JOIN 用到就不算)。"""
    return all(
        column.find_ancestor(exp.Join) in joins
        for column in facts.expression.find_all(exp.Column)
        if column.table == alias
    )


def _free_alias(name: str, used: set[str]) -> str:
    alias, index = name, 1
    while alias in used:
        index += 1
        alias = f"{name}_{index}"
    return alias


def _path_joins(
    facts: TableRefs, detour: sqlsemantic.Detour, subject: str, target: str
) -> list[exp.Join] | None:
    """默认归属路径逐段外键的 JOIN;末段沿用目标维度原别名,外层引用不用改。"""
    used = set(facts.aliases)
    source = subject
    joins: list[exp.Join] = []
    for index, edge in enumerate(detour.canonical):
        if len(edge.source_columns) != len(edge.target_columns):
            return None
        last = index == len(detour.canonical) - 1
        alias = target if last else _free_alias(edge.target_key[1], used)
        used.add(alias)
        joins.append(
            exp.Join(
                this=exp.Table(
                    this=exp.to_identifier(edge.target_key[1]),
                    db=exp.to_identifier(edge.target_key[0]),
                    alias=exp.TableAlias(this=exp.to_identifier(alias)),
                ),
                on=exp.and_(
                    *(
                        exp.EQ(
                            this=exp.column(column, table=source),
                            expression=exp.column(peer, table=alias),
                        )
                        for column, peer in zip(
                            edge.source_columns, edge.target_columns, strict=True
                        )
                    )
                ),
            )
        )
        source = alias
    return joins


def _detour_plan(
    facts: TableRefs, detour: sqlsemantic.Detour
) -> tuple[exp.Select, exp.Join, exp.Join, list[exp.Join]] | None:
    """绕行连接可确定改写时,给出所在 SELECT、两条旧 JOIN 与默认路径的新 JOIN。"""
    subject, other, target = (
        _only_alias(facts, key) for key in (detour.subject, detour.other, detour.target)
    )
    if subject is None or other is None or target is None:
        return None
    join_other, join_target = _only_join(facts, detour.other), _only_join(facts, detour.target)
    select = join_other.find_ancestor(exp.Select) if join_other is not None else None
    if join_other is None or join_target is None or select is None:
        return None
    if (
        join_target.find_ancestor(exp.Select) is not select
        or not sqlsemantic.join_is_inner(join_other)
        or not sqlsemantic.join_is_inner(join_target)
    ):
        return None
    if not _only_referenced_in(facts, other, (join_other, join_target)):
        return None
    if _pair_aliases(join_other) != {subject, other} or _pair_aliases(join_target) != {
        other,
        target,
    }:
        return None
    path = _path_joins(facts, detour, subject, target)
    return None if path is None else (select, join_other, join_target, path)


def _rewire_detour(facts: TableRefs, detour: sqlsemantic.Detour) -> bool:
    """把一处绕行连接原地换成默认归属路径;形态不合返回 False。"""
    plan = _detour_plan(facts, detour)
    if plan is None:
        return False
    select, join_other, join_target, path = plan
    joins = cast("list[exp.Join]", select.args.get("joins") or [])
    index = joins.index(join_other)
    rest = [join for join in joins if join is not join_other and join is not join_target]
    select.set("joins", [*rest[:index], *path, *rest[index:]])
    return True


__all__ = [
    "NOTE_PREFIX",
    "attribution_clarification",
    "attribution_notes",
    "insight_items",
    "named_route",
    "repair_attribution_join",
]

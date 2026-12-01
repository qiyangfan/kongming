"""归属路径不唯一:回答附口径说明,一轮自愈仍绕行时反问候选归属而不是通用失败。"""
# pyright: reportPrivateUsage=false

from dataclasses import replace

import pytest

from kongming_agent import sqlattribution, sqlsemantic
from kongming_agent.schemagraph import GraphColumn, GraphForeignKey, GraphTable, SchemaGraph

S = "sakila"

_BY_STAFF = (
    "SELECT s.store_id, COUNT(DISTINCT r.rental_id) FROM sakila.rental r"
    " JOIN sakila.staff st ON r.staff_id = st.staff_id"
    " JOIN sakila.store s ON st.store_id = s.store_id GROUP BY s.store_id"
)
_BY_INVENTORY = (
    "SELECT s.store_id, COUNT(DISTINCT r.rental_id) FROM sakila.rental r"
    " JOIN sakila.inventory i ON r.inventory_id = i.inventory_id"
    " JOIN sakila.store s ON i.store_id = s.store_id GROUP BY s.store_id"
)
_PAYMENT_BY_STAFF = (
    "SELECT s.store_id, SUM(p.amount) FROM sakila.payment p"
    " JOIN sakila.staff st ON p.staff_id = st.staff_id"
    " JOIN sakila.store s ON st.store_id = s.store_id GROUP BY s.store_id"
)


def _table(
    name: str, cols: list[tuple[str, str]], pk: list[str], role: str, comment: str = ""
) -> GraphTable:
    return GraphTable(S, name, comment, tuple(GraphColumn(c, t) for c, t in cols), tuple(pk), role)


def _fk(source: str, sc: str, target: str, tc: str) -> GraphForeignKey:
    return GraphForeignKey(S, source, (sc,), S, target, (tc,))


def _graph() -> SchemaGraph:
    tables = [
        _table(
            "rental",
            [
                ("rental_id", "integer"),
                ("inventory_id", "integer"),
                ("customer_id", "integer"),
                ("staff_id", "integer"),
            ],
            ["rental_id"],
            "event",
            "租赁记录",
        ),
        _table(
            "payment",
            [
                ("payment_id", "integer"),
                ("rental_id", "integer"),
                ("customer_id", "integer"),
                ("staff_id", "integer"),
                ("amount", "numeric"),
            ],
            ["payment_id"],
            "amount",
            "支付明细",
        ),
        _table(
            "staff",
            [("staff_id", "integer"), ("store_id", "integer")],
            ["staff_id"],
            "dimension",
            "员工档案",
        ),
        _table(
            "store",
            [("store_id", "integer"), ("manager_staff_id", "integer")],
            ["store_id"],
            "dimension",
        ),
        _table(
            "inventory",
            [("inventory_id", "integer"), ("film_id", "integer"), ("store_id", "integer")],
            ["inventory_id"],
            "dimension",
            "影片库存",
        ),
        _table(
            "customer",
            [("customer_id", "integer"), ("store_id", "integer")],
            ["customer_id"],
            "dimension",
            "客户档案",
        ),
        _table(
            "film",
            [("film_id", "integer"), ("rental_rate", "numeric")],
            ["film_id"],
            "dimension",
            "影片",
        ),
    ]
    fks = [
        _fk("payment", "rental_id", "rental", "rental_id"),
        _fk("payment", "customer_id", "customer", "customer_id"),
        _fk("payment", "staff_id", "staff", "staff_id"),
        _fk("rental", "customer_id", "customer", "customer_id"),
        _fk("rental", "staff_id", "staff", "staff_id"),
        _fk("rental", "inventory_id", "inventory", "inventory_id"),
        _fk("customer", "store_id", "store", "store_id"),
        _fk("inventory", "film_id", "film", "film_id"),
        _fk("staff", "store_id", "store", "store_id"),
        _fk("store", "manager_staff_id", "staff", "staff_id"),
        _fk("inventory", "store_id", "store", "store_id"),
    ]
    return SchemaGraph(tuple(tables), tuple(fks), complete=True)


def _single_route_graph() -> SchemaGraph:
    flight = _table(
        "visit",
        [("visit_id", "integer"), ("store_id", "integer"), ("visited_at", "timestamp")],
        ["visit_id"],
        "event",
        "到店记录",
    )
    store = _table("store", [("store_id", "integer")], ["store_id"], "dimension", "门店")
    return SchemaGraph(
        (flight, store), (_fk("visit", "store_id", "store", "store_id"),), complete=True
    )


def _role_playing_graph() -> SchemaGraph:
    flight = GraphTable(
        S,
        "flight",
        "航班",
        (
            GraphColumn("flight_id", "integer"),
            GraphColumn("origin_city_id", "integer", "出发城市"),
            GraphColumn("dest_city_id", "integer", "到达城市"),
        ),
        ("flight_id",),
        "event",
    )
    city = _table("city", [("city_id", "integer")], ["city_id"], "dimension", "城市")
    return SchemaGraph(
        (flight, city),
        (
            _fk("flight", "origin_city_id", "city", "city_id"),
            _fk("flight", "dest_city_id", "city", "city_id"),
        ),
        complete=True,
    )


def test_note_names_used_route_and_alternatives() -> None:
    notes = sqlattribution.attribution_notes(_BY_STAFF, _graph(), "每个门店的租赁笔数")
    assert len(notes) == 1
    assert "「租赁记录 → 员工档案 → store」" in notes[0]
    assert "影片库存" in notes[0] and "客户档案" in notes[0]
    assert notes[0].startswith("口径说明")


def test_question_naming_a_route_gets_no_note() -> None:
    graph = _graph()
    assert sqlattribution.attribution_notes(_BY_STAFF, graph, "按员工所属门店统计租赁笔数") == []
    assert (
        sqlattribution.attribution_notes(_BY_INVENTORY, graph, "按库存所在门店统计租赁笔数") == []
    )


_VISIT_BY_STORE = (
    "SELECT s.store_id, COUNT(v.visit_id) FROM sakila.visit v"
    " JOIN sakila.store s ON v.store_id = s.store_id GROUP BY 1"
)
_FLIGHT_BY_DEST = (
    "SELECT c.city_id, COUNT(f.flight_id) FROM sakila.flight f"
    " JOIN sakila.city c ON f.dest_city_id = c.city_id GROUP BY 1"
)


def test_single_route_has_no_note() -> None:
    assert (
        sqlattribution.attribution_notes(
            _VISIT_BY_STORE, _single_route_graph(), "每个门店的到店次数"
        )
        == []
    )


def test_direct_role_playing_fks_are_distinguished() -> None:
    notes = sqlattribution.attribution_notes(
        _FLIGHT_BY_DEST, _role_playing_graph(), "每个城市的航班数"
    )
    assert len(notes) == 1
    assert "到达城市" in notes[0] and "出发城市" in notes[0]


def test_table_only_joined_for_filtering_is_not_a_fact() -> None:
    """客户表只用于筛选时不替它出说明;说明只跟随被统计的事实表。"""
    sql = _BY_STAFF.replace(
        "GROUP BY",
        "JOIN sakila.customer c ON r.customer_id = c.customer_id WHERE c.store_id = 1 GROUP BY",
    )
    notes = sqlattribution.attribution_notes(sql, _graph(), "每个门店的租赁笔数")
    assert len(notes) == 1
    assert "「租赁记录 → 员工档案 → store」" in notes[0]


def test_amount_fact_is_noted_too() -> None:
    notes = sqlattribution.attribution_notes(_PAYMENT_BY_STAFF, _graph(), "每个门店的支付总额")
    assert len(notes) == 1
    assert "「支付明细 → 员工档案 → store」" in notes[0]
    assert "客户档案" in notes[0]


def test_clarification_lists_candidate_routes() -> None:
    clarify = sqlattribution.attribution_clarification(
        _BY_INVENTORY, _graph(), "每个门店的租赁笔数"
    )
    assert clarify is not None
    assert "请确认" in clarify
    assert "影片库存" in clarify and "员工档案" in clarify and "客户档案" in clarify


def test_no_clarification_when_default_route_or_question_decides() -> None:
    graph = _graph()
    assert sqlattribution.attribution_clarification(_BY_STAFF, graph, "每个门店的租赁笔数") is None
    assert (
        sqlattribution.attribution_clarification(_BY_INVENTORY, graph, "按员工所属门店统计租赁笔数")
        is None
    )


def test_no_clarification_for_single_route() -> None:
    assert (
        sqlattribution.attribution_clarification(
            _VISIT_BY_STORE, _single_route_graph(), "每个门店的到店次数"
        )
        is None
    )


def test_incomplete_graph_is_silent() -> None:
    graph = SchemaGraph(_graph().tables, _graph().foreign_keys, complete=False)
    assert sqlattribution.attribution_notes(_BY_STAFF, graph, "每个门店的租赁笔数") == []
    assert (
        sqlattribution.attribution_clarification(_BY_INVENTORY, graph, "每个门店的租赁笔数") is None
    )


def test_grouping_by_foreign_key_column_is_still_attribution() -> None:
    """只按 st.store_id 分组、没有关联门店表:同样是把事件归到门店,也要出说明。"""
    sql = (
        "SELECT st.store_id, COUNT(*) FROM sakila.rental r"
        " JOIN sakila.staff st ON r.staff_id = st.staff_id GROUP BY st.store_id"
    )
    notes = sqlattribution.attribution_notes(sql, _graph(), "每个门店的租赁笔数")
    assert len(notes) == 1
    assert "「租赁记录 → 员工档案 → store」" in notes[0]


def test_detour_reports_shorter_alternatives() -> None:
    """绕了远路到维度表(支付单 → 租赁单 → 库存 → 门店):本有更短的归属没有采用。"""
    sql = (
        "SELECT s.store_id, SUM(p.amount) FROM sakila.payment p"
        " JOIN sakila.rental r ON p.rental_id = r.rental_id"
        " JOIN sakila.inventory i ON r.inventory_id = i.inventory_id"
        " JOIN sakila.store s ON i.store_id = s.store_id GROUP BY s.store_id"
    )
    notes = sqlattribution.attribution_notes(sql, _graph(), "每个门店的租金收入")
    assert len(notes) == 1
    assert "「支付明细 → 租赁记录 → 影片库存 → store」" in notes[0]
    assert "员工档案" in notes[0] and "客户档案" in notes[0]


def test_detour_guidance_covers_all_columns_of_composite_fk() -> None:
    """修正方向须写明复合外键的每一列;只写首列会给出不完整的连接条件。"""
    event = _table(
        "event",
        [("event_id", "integer"), ("a", "integer"), ("b", "integer"), ("c", "integer")],
        ["event_id"],
        "event",
        "事件",
    )
    dim = _table("dim", [("a", "integer"), ("b", "integer")], ["a", "b"], "dimension", "维度")
    detour = _table(
        "detour",
        [("a", "integer"), ("b", "integer"), ("c", "integer")],
        ["a", "b"],
        "dimension",
        "绕行表",
    )
    graph = SchemaGraph(
        (event, dim, detour),
        (
            GraphForeignKey(S, "event", ("a", "b"), S, "dim", ("a", "b")),
            GraphForeignKey(S, "event", ("c",), S, "detour", ("c",)),
            GraphForeignKey(S, "detour", ("a", "b"), S, "dim", ("a", "b")),
        ),
        complete=True,
    )
    sql = (
        "SELECT d.a, COUNT(*) FROM sakila.event e"
        " JOIN sakila.detour x ON e.c = x.c"
        " JOIN sakila.dim d ON x.a = d.a AND x.b = d.b"
        " GROUP BY d.a"
    )
    verdict = sqlsemantic.validate_semantics(sql, graph, "每个维度的事件数")
    guidance = " ".join(
        v.guidance for v in verdict.violations if v.category == "ATTRIBUTION_BYPASS"
    )
    assert "event.a = dim.a AND event.b = dim.b" in guidance


def test_direct_route_is_not_made_ambiguous_by_detours() -> None:
    """最直接的走法(租赁记录 → 员工)不因存在更长的绕路而被当成歧义。"""
    sql = (
        "SELECT COUNT(*) FROM sakila.rental r"
        " JOIN sakila.staff st ON r.staff_id = st.staff_id"
        " JOIN sakila.store s ON st.store_id = s.store_id"
        " JOIN sakila.address a ON s.address_id = a.address_id"
    )
    notes = sqlattribution.attribution_notes(sql, _graph(), "员工的门店地址所在的城市")
    assert notes == []


def test_films_mention_does_not_name_film_inventory() -> None:
    """问句里的「影片分类」说的是影片表,不等于点名「影片库存」:不能因此放行经库存的归属。"""
    sql = (
        "SELECT s.store_id, SUM(p.amount) FROM sakila.payment p"
        " JOIN sakila.rental r ON p.rental_id = r.rental_id"
        " JOIN sakila.inventory i ON r.inventory_id = i.inventory_id"
        " JOIN sakila.store s ON i.store_id = s.store_id GROUP BY s.store_id"
    )
    graph = _graph()
    assert sqlattribution.named_route(sql, graph, "每个门店影片分类的租金收入") is False
    assert sqlattribution.named_route(sql, graph, "按库存所在门店统计租金收入") is True


def test_named_route_does_not_waive_other_bypasses() -> None:
    """问句只点名了一条归属路径时,另一条未点名的绕行不能被一起放行。"""
    sql = (
        "SELECT s.store_id, st.staff_id, SUM(p.amount) FROM sakila.payment p"
        " JOIN sakila.rental r ON p.rental_id = r.rental_id"
        " JOIN sakila.inventory i ON r.inventory_id = i.inventory_id"
        " JOIN sakila.store s ON i.store_id = s.store_id"
        " JOIN sakila.staff st ON r.staff_id = st.staff_id"
        " GROUP BY s.store_id, st.staff_id"
    )
    assert sqlattribution.named_route(sql, _graph(), "按库存所在门店统计租金收入") is False
    assert (
        sqlattribution.named_route(sql, _graph(), "按员工所属门店、库存所在门店统计租金收入")
        is False
    )


def test_clarification_covers_the_pair_the_guard_flagged() -> None:
    """金额表经租赁单、库存绕到门店:反问以被汇总的金额表为起点,列出候选归属。"""
    sql = (
        "SELECT s.store_id, SUM(p.amount) FROM sakila.payment p"
        " JOIN sakila.rental r ON p.rental_id = r.rental_id"
        " JOIN sakila.inventory i ON r.inventory_id = i.inventory_id"
        " JOIN sakila.store s ON i.store_id = s.store_id GROUP BY s.store_id"
    )
    clarify = sqlattribution.attribution_clarification(sql, _graph(), "每个门店影片分类的租金收入")
    assert clarify is not None
    assert "「支付明细 → 租赁记录 → 影片库存 → store」" in clarify
    assert "「支付明细 → 员工档案 → store」（默认）" in clarify


def test_note_keeps_the_dimension_the_question_asks_about() -> None:
    """同一首段外键下既有「员工」又有「门店」两处分歧:问门店就只说明门店。"""
    base = _graph()
    store = replace(next(t for t in base.tables if t.table_name == "store"), comment="门店")
    graph = SchemaGraph(
        tuple(store if t.table_name == "store" else t for t in base.tables),
        base.foreign_keys,
        complete=True,
    )
    sql = (
        "SELECT s.store_id, SUM(p.amount) FROM sakila.payment p"
        " JOIN sakila.rental r ON p.rental_id = r.rental_id"
        " JOIN sakila.staff st ON r.staff_id = st.staff_id"
        " JOIN sakila.store s ON st.store_id = s.store_id GROUP BY s.store_id"
    )
    notes = sqlattribution.attribution_notes(sql, graph, "每个门店的租金收入")
    assert len(notes) == 1
    assert "「门店」按「支付明细 → 租赁记录 → 员工档案 → 门店」关联统计" in notes[0]
    assert "「支付明细 → 员工档案 → 门店」" in notes[0]  # 同名中间表,写全路径


def test_staff_via_amount_table_is_a_bypass() -> None:
    """事件自身的员工外键没用上,改从金额表的员工外键连过去:同样是归属绕行。"""
    sql = (
        "SELECT s.store_id, COUNT(DISTINCT r.rental_id) FROM sakila.rental r"
        " JOIN sakila.payment p ON p.rental_id = r.rental_id"
        " JOIN sakila.staff st ON p.staff_id = st.staff_id"
        " JOIN sakila.store s ON st.store_id = s.store_id GROUP BY s.store_id"
    )
    verdict = sqlsemantic.validate_semantics(sql, _graph(), "每个门店的租赁笔数")
    assert "ATTRIBUTION_BYPASS" in verdict.categories


def test_aggregated_fact_on_path_is_not_a_route_name() -> None:
    """问「租赁笔数和支付金额按门店」必然提到租赁单:那是在说统计对象,
    不能因此认定问句替支付单点名了「经租赁单、库存」这条归属。"""
    sql = (
        "SELECT s.store_id, COUNT(DISTINCT r.rental_id), SUM(p.amount)"
        " FROM sakila.rental r"
        " JOIN sakila.inventory i ON r.inventory_id = i.inventory_id"
        " JOIN sakila.store s ON i.store_id = s.store_id"
        " LEFT JOIN sakila.payment p ON p.rental_id = r.rental_id GROUP BY s.store_id"
    )
    assert (
        sqlattribution.named_route(sql, _graph(), "按租赁月份统计每个门店的租赁笔数和总支付金额")
        is False
    )
    assert sqlattribution.named_route(sql, _graph(), "按库存所在门店统计租赁笔数和支付金额") is True


# ── 归属绕行的确定性改写 ──

_DETOUR_INVENTORY = (
    "SELECT s.store_id, COUNT(DISTINCT r.rental_id) FROM sakila.rental r"
    " JOIN sakila.inventory i ON r.inventory_id = i.inventory_id"
    " JOIN sakila.store s ON i.store_id = s.store_id GROUP BY s.store_id"
)
_DETOUR_RENTAL_STAFF = (
    "SELECT st.staff_id, SUM(p.amount) FROM sakila.payment p"
    " JOIN sakila.rental r ON p.rental_id = r.rental_id"
    " JOIN sakila.staff st ON r.staff_id = st.staff_id GROUP BY st.staff_id"
)


def test_repair_rewrites_multi_hop_detour_to_default_path() -> None:
    """库存只作连接:两跳绕行原地换成「租赁 → 员工 → 门店」,目标别名照旧。"""
    graph = _graph()
    fixed = sqlattribution.repair_attribution_join(_DETOUR_INVENTORY, graph, "每个门店的租赁笔数")
    assert fixed is not None
    assert "r.staff_id = staff.staff_id" in fixed and "staff.store_id = s.store_id" in fixed
    assert "sakila.inventory" not in fixed
    assert sqlsemantic.validate_semantics(fixed, graph, "每个门店的租赁笔数").passed
    assert sqlsemantic.validate_bridge_joins(fixed, graph).passed


def test_repair_rewrites_one_hop_detour() -> None:
    """支付单自己有员工外键,却经租赁单绕过去:直接改成支付单的员工外键。"""
    graph = _graph()
    assert (
        "ATTRIBUTION_BYPASS"
        in sqlsemantic.validate_semantics(
            _DETOUR_RENTAL_STAFF, graph, "每位员工的支付总额"
        ).categories
    )
    fixed = sqlattribution.repair_attribution_join(
        _DETOUR_RENTAL_STAFF, graph, "每位员工的支付总额"
    )
    assert fixed is not None
    assert "p.staff_id = st.staff_id" in fixed and "sakila.rental" not in fixed


def test_repair_avoids_alias_collision() -> None:
    """中间表名已被别的别名占用时另起别名,不覆盖模型已有的别名。"""
    sql = _DETOUR_INVENTORY.replace(
        "sakila.inventory i ON r.inventory_id = i.inventory_id"
        " JOIN sakila.store s ON i.store_id = s.store_id",
        "sakila.inventory staff ON r.inventory_id = staff.inventory_id"
        " JOIN sakila.store s ON staff.store_id = s.store_id",
    )
    fixed = sqlattribution.repair_attribution_join(sql, _graph(), "每个门店的租赁笔数")
    assert fixed is not None
    assert "AS staff_2 ON r.staff_id = staff_2.staff_id" in fixed
    assert "staff_2.store_id = s.store_id" in fixed


@pytest.mark.parametrize(
    "sql",
    [
        # 库存列还被投影用到
        _DETOUR_INVENTORY.replace(
            "SELECT s.store_id,", "SELECT s.store_id, i.store_id AS inventory_store,"
        ),
        # 目标维度的连接带额外条件
        _DETOUR_INVENTORY.replace(
            "ON i.store_id = s.store_id", "ON i.store_id = s.store_id AND s.store_id > 1"
        ),
        # 外连接不保证逐行对应
        _DETOUR_INVENTORY.replace(" JOIN sakila.inventory i", " LEFT JOIN sakila.inventory i"),
        # 绕行表还被别的 JOIN 引用
        _DETOUR_INVENTORY.replace(
            "GROUP BY s.store_id",
            "JOIN sakila.customer c ON i.store_id = c.store_id GROUP BY s.store_id",
        ),
        # 绕行表不是主体表直连
        _DETOUR_INVENTORY.replace(
            "sakila.rental r JOIN sakila.inventory i ON r.inventory_id = i.inventory_id",
            "sakila.rental r JOIN sakila.customer c ON r.customer_id = c.customer_id"
            " JOIN sakila.inventory i ON c.store_id = i.store_id",
        ).replace("ON i.store_id = s.store_id", "ON i.inventory_id = s.inventory_id"),
    ],
)
def test_repair_declines_shapes_it_cannot_prove(sql: str) -> None:
    assert sqlattribution.repair_attribution_join(sql, _graph(), "每个门店的租赁笔数") is None

"""收入/消费类金额的来源校验:问句要交易金额时,聚合必须取自金额角色表。"""
# pyright: reportPrivateUsage=false

from kongming_agent import sqlamount
from kongming_agent.schemagraph import GraphColumn, GraphForeignKey, GraphTable, SchemaGraph

S = "sakila"

_PRICE_SUM = (
    "SELECT s.store_id, SUM(f.rental_rate) AS revenue"
    " FROM sakila.rental r JOIN sakila.inventory i ON i.inventory_id = r.inventory_id"
    " JOIN sakila.film f ON i.film_id = f.film_id"
    " JOIN sakila.store s ON i.store_id = s.store_id GROUP BY s.store_id"
)
_AMOUNT_SUM = (
    "SELECT s.store_id, SUM(p.amount) AS revenue"
    " FROM sakila.payment p JOIN sakila.staff st ON p.staff_id = st.staff_id"
    " JOIN sakila.store s ON st.store_id = s.store_id GROUP BY s.store_id"
)


def _table(
    name: str, cols: list[tuple[str, str]], pk: list[str], role: str, comment: str = ""
) -> GraphTable:
    return GraphTable(S, name, comment, tuple(GraphColumn(c, t) for c, t in cols), tuple(pk), role)


def _fk(source: str, sc: str, target: str, tc: str) -> GraphForeignKey:
    return GraphForeignKey(S, source, (sc,), S, target, (tc,))


def _graph(*, amount_table: bool = True, roles: str | None = None) -> SchemaGraph:
    def role(named: str) -> str:
        return roles or named

    tables = [
        _table(
            "rental",
            [("rental_id", "integer"), ("rental_date", "timestamp"), ("inventory_id", "integer")],
            ["rental_id"],
            role("event"),
            "租赁单",
        ),
        _table(
            "film",
            [("film_id", "integer"), ("rental_rate", "numeric"), ("title", "text")],
            ["film_id"],
            role("dimension"),
            "影片",
        ),
        _table(
            "inventory",
            [("inventory_id", "integer"), ("film_id", "integer"), ("store_id", "integer")],
            ["inventory_id"],
            role("dimension"),
        ),
        _table(
            "staff",
            [("staff_id", "integer"), ("store_id", "integer")],
            ["staff_id"],
            role("dimension"),
        ),
        _table("store", [("store_id", "integer")], ["store_id"], role("dimension"), "门店"),
    ]
    fks = [
        _fk("rental", "inventory_id", "inventory", "inventory_id"),
        _fk("inventory", "film_id", "film", "film_id"),
        _fk("inventory", "store_id", "store", "store_id"),
        _fk("staff", "store_id", "store", "store_id"),
    ]
    if amount_table:
        tables.append(
            _table(
                "payment",
                [
                    ("payment_id", "integer"),
                    ("rental_id", "integer"),
                    ("staff_id", "integer"),
                    ("amount", "numeric"),
                ],
                ["payment_id"],
                role("amount"),
                "支付单",
            )
        )
        fks.extend(
            [
                _fk("payment", "rental_id", "rental", "rental_id"),
                _fk("payment", "staff_id", "staff", "staff_id"),
            ]
        )
    return SchemaGraph(tuple(tables), tuple(fks), complete=True)


def test_revenue_question_rejects_price_sum() -> None:
    """问的是收入却把定价列相加:拒绝,并指明该取哪张金额表的哪一列。"""
    verdict = sqlamount.validate_amount_source(
        _PRICE_SUM, _graph(), "每个门店租金收入最高的影片分类"
    )
    assert verdict.passed is False
    assert verdict.categories == [sqlamount.CATEGORY_AMOUNT_SOURCE]
    detail = " ".join(f"{v.detail} {v.guidance}" for v in verdict.violations)
    assert "sakila.payment" in detail and "amount" in detail and "rental_rate" in detail


def test_price_question_keeps_price_aggregate() -> None:
    verdict = sqlamount.validate_amount_source(_PRICE_SUM, _graph(), "各门店影片的平均租金定价之和")
    assert verdict.passed is True, verdict.violations


def test_revenue_from_amount_table_passes() -> None:
    verdict = sqlamount.validate_amount_source(_AMOUNT_SUM, _graph(), "每个门店的租金收入")
    assert verdict.passed is True, verdict.violations


def test_schema_without_amount_table_is_not_judged() -> None:
    """没有金额角色表时无从判定「定价不是收入」,不做猜测性拒绝。"""
    verdict = sqlamount.validate_amount_source(
        _PRICE_SUM, _graph(amount_table=False), "每个门店的租金收入"
    )
    assert verdict.passed is True, verdict.violations


def test_unknown_roles_skip_the_rule() -> None:
    """外键未声明、角色全是 unknown 的数据源(如 Olist):规则不参与。"""
    verdict = sqlamount.validate_amount_source(
        _PRICE_SUM, _graph(roles="unknown"), "每个门店的租金收入"
    )
    assert verdict.passed is True, verdict.violations


def test_amount_sourced_select_may_carry_extra_price_metric() -> None:
    sql = (
        "SELECT SUM(p.amount), AVG(f.rental_rate) FROM sakila.payment p"
        " JOIN sakila.rental r ON p.rental_id = r.rental_id"
        " JOIN sakila.inventory i ON r.inventory_id = i.inventory_id"
        " JOIN sakila.film f ON i.film_id = f.film_id"
    )
    verdict = sqlamount.validate_amount_source(sql, _graph(), "租金收入和平均定价")
    assert verdict.passed is True, verdict.violations


def test_cte_body_is_checked() -> None:
    sql = (
        "WITH ranked AS (SELECT s.store_id, SUM(f.rental_rate) AS revenue"
        " FROM sakila.rental r JOIN sakila.inventory i ON i.inventory_id = r.inventory_id"
        " JOIN sakila.film f ON i.film_id = f.film_id"
        " JOIN sakila.store s ON i.store_id = s.store_id GROUP BY s.store_id)"
        " SELECT * FROM ranked"
    )
    verdict = sqlamount.validate_amount_source(sql, _graph(), "租金收入最高的门店")
    assert verdict.passed is False
    assert verdict.categories == [sqlamount.CATEGORY_AMOUNT_SOURCE]


def test_unqualified_price_column_is_resolved() -> None:
    sql = (
        "SELECT SUM(rental_rate) FROM sakila.rental r"
        " JOIN sakila.inventory i ON i.inventory_id = r.inventory_id"
        " JOIN sakila.film f ON i.film_id = f.film_id"
    )
    verdict = sqlamount.validate_amount_source(sql, _graph(), "租金总收入")
    assert verdict.passed is False, verdict.violations


def test_count_is_not_read_as_amount() -> None:
    sql = "SELECT COUNT(*) FROM sakila.payment p JOIN sakila.rental r ON p.rental_id = r.rental_id"
    verdict = sqlamount.validate_amount_source(sql, _graph(), "支付笔数")
    assert verdict.passed is True, verdict.violations


def test_explicit_price_word_keeps_price_aggregate() -> None:
    """问句明确在说定价口径(如按定价折算的收入):那不是实际交易金额,不判。"""
    verdict = sqlamount.validate_amount_source(_PRICE_SUM, _graph(), "按定价折算的租金收入")
    assert verdict.passed is True, verdict.violations


def test_mentioning_a_table_is_not_an_escape() -> None:
    """问句顺带提到某张表(影片分类)不构成放行:收入仍须取自金额表。"""
    verdict = sqlamount.validate_amount_source(_PRICE_SUM, _graph(), "影片租金收入合计")
    assert verdict.passed is False, verdict.violations

"""SQL 表引用通用判定:自愈时补全清单里缺失的表结构。"""
# pyright: reportPrivateUsage=false

from kongming_agent.schemagraph import GraphColumn, GraphTable
from kongming_agent.sqlquery import complete_hint, table_hint_line
from tests.test_sqlattribution import _graph  # 同一份租赁测试图,避免各测试文件重复拼装

_HINT = "sakila.rental(rental_id(integer), staff_id(integer))\nsakila.staff(staff_id(integer))"
_PAYMENT_LINE = (
    "sakila.payment(payment_id(integer), rental_id(integer), customer_id(integer),"
    " staff_id(integer), amount(numeric))"
)


def test_complete_hint_adds_named_table_missing_from_hint() -> None:
    """自愈指令点名的表不在清单里:补一行与清单同构的表头,图事实才会跟着注入。"""
    hint = complete_hint(_HINT, "收入取自金额表 sakila.payment 的金额列(amount)", _graph())
    assert hint.startswith(_HINT)
    assert _PAYMENT_LINE in hint


def test_complete_hint_keeps_tables_already_listed() -> None:
    assert complete_hint(_HINT, "按 sakila.staff 的外键关联", _graph()) == _HINT


def test_complete_hint_ignores_unknown_or_absent() -> None:
    graph = _graph()
    assert complete_hint(_HINT, "列 a.store_id = b.store_id 有误", graph) == _HINT
    assert complete_hint(_HINT, "金额表 sakila.payment", None) == _HINT
    assert complete_hint("", "金额表 sakila.payment", graph) == ""  # 空清单走既有占位文案


def test_table_hint_line_matches_control_plane_shape() -> None:
    table = GraphTable(
        "sakila",
        "payment",
        "支付单(按租赁单收款)",
        (GraphColumn("payment_id", "integer"), GraphColumn("amount", "numeric")),
        ("payment_id",),
        "amount",
    )
    line = "sakila.payment(payment_id(integer), amount(numeric)) -- 支付单(按租赁单收款)"
    assert table_hint_line(table) == line

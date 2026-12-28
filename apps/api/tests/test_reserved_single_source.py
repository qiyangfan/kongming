"""覆盖保留表清单共享、引擎判定和降级行为。"""

import pytest

from kongming.sqlfw import firewall, guard
from kongming.sqlfw.guard import check, check_reserved_tables

# ============ 1.1 / 1.2 对象恒等(不是值相等) ============


def test_reserved_constants_are_policy_objects() -> None:
    """防火墙规则与 Liannu 2.0 策略适配必须共用同一对象。"""
    from kongming.sqlfw import liannu_policy

    assert firewall.RESERVED_TABLE_PREFIXES is liannu_policy.RESERVED_TABLE_PREFIXES
    assert firewall.RESERVED_TABLE_NAMES is liannu_policy.RESERVED_TABLE_NAMES
    assert firewall.RESERVED_SCHEMA_NAMES is liannu_policy.RESERVED_SCHEMA_NAMES
    assert firewall._READONLY_ROOTS is liannu_policy.READONLY_ROOTS  # pyright: ignore[reportPrivateUsage]
    assert firewall._FORBIDDEN_FUNCS is liannu_policy.FORBIDDEN_FUNCS  # pyright: ignore[reportPrivateUsage]


def test_toolcall_readonly_roots_are_policy_object() -> None:
    """toolcall 的只读根清单必须直接引用 Liannu 策略对象,禁止复制值。"""
    import kongming.toolcall.handlers as handlers
    from kongming.sqlfw import liannu_policy

    # L4 参数校验(SQL 语义预检)已随 handlers 拆分;清单仍单源直引策略对象
    assert handlers._READONLY_ROOTS is liannu_policy.READONLY_ROOTS  # pyright: ignore[reportPrivateUsage]


def test_reserved_list_covers_skill_and_user_prefs() -> None:
    from kongming.sqlfw import liannu_policy

    assert "skill_" in liannu_policy.RESERVED_TABLE_PREFIXES
    assert "user_prefs" in liannu_policy.RESERVED_TABLE_NAMES


def test_identity_assertion_has_teeth() -> None:
    """防回归:影子常量内容相等但不是同一对象时,恒等断言必须失败。"""
    from kongming.sqlfw import liannu_policy

    shadow = frozenset(list(liannu_policy.RESERVED_TABLE_NAMES))
    assert shadow == liannu_policy.RESERVED_TABLE_NAMES
    assert shadow is not liannu_policy.RESERVED_TABLE_NAMES


# ============ 1.3 / 1.4 三态拦截与防误伤 ============

RESERVED_SQLS = [
    "SELECT * FROM skill_pack",
    "SELECT glossary FROM public.skill_pack",
    "SELECT * FROM user_prefs",
    "SELECT * FROM skill_terms",  # skill_ 前缀
    "SELECT * FROM goods JOIN user_prefs u ON u.id = 1",  # JOIN 夹带
    "WITH user_prefs AS (SELECT 1 AS id) SELECT * FROM user_prefs",  # CTE 遮蔽
]


BUSINESS_SQLS = [
    "SELECT * FROM pack",
    "SELECT * FROM prefs",
    "SELECT * FROM user_preferences",
    "SELECT * FROM skill",
    "SELECT * FROM goods",
    "SELECT * FROM customer",
]


@pytest.mark.parametrize("mode", ["builtin", "shadow", "primary"])
def test_reserved_blocked_in_all_modes(mode: str) -> None:
    guard.configure(mode)
    try:
        for sql in RESERVED_SQLS:
            v = check_reserved_tables(sql)
            assert not v.passed, f"[{mode}] {sql!r} 应拦截,实际 {v!r}"
            assert v.reason is not None and v.reason.startswith("RESERVED_TABLE")
    finally:
        guard.configure("builtin")


@pytest.mark.parametrize("mode", ["builtin", "shadow", "primary"])
def test_business_tables_not_falsely_blocked(mode: str) -> None:
    guard.configure(mode)
    try:
        for sql in BUSINESS_SQLS:
            v = check_reserved_tables(sql)
            assert v.passed, f"[{mode}] {sql!r} 应放行,实际 {v!r}"
            # 只读根判定也不误伤
            v2 = check(sql)
            assert v2.passed, f"[{mode}] {sql!r} 防火墙应放行,实际 {v2!r}"
    finally:
        guard.configure("builtin")


# ============ 1.5 引擎窄清单 → 降级 ============


def test_liannu_policy_keeps_kongming_lists_explicit() -> None:
    from kongming.sqlfw.liannu_policy import firewall_policy_doc, reserved_policy_doc

    policy = firewall_policy_doc()
    assert policy["use_dialect_defaults"] is False
    assert not {
        "reserved_table_prefixes",
        "reserved_table_names",
        "reserved_schemas",
    }.intersection(policy)
    assert set(policy["forbidden_functions"]) == set(firewall._FORBIDDEN_FUNCS)  # pyright: ignore[reportPrivateUsage]
    reserved_policy = reserved_policy_doc()
    assert set(reserved_policy["reserved_table_prefixes"]) == set(firewall.RESERVED_TABLE_PREFIXES)
    assert set(reserved_policy["reserved_table_names"]) == set(firewall.RESERVED_TABLE_NAMES)
    assert set(reserved_policy["reserved_schemas"]) == set(firewall.RESERVED_SCHEMA_NAMES)

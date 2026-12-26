"""SQL 防火墙测试:nl2sql spec「SQL 操作权限强制只读」全部场景 +
sqlfw 实现的边界。用例清单单源在 kongming.sqlfw.case_corpus。"""

from kongming.sqlfw.case_corpus import (
    FW_BLOCK,
    FW_PASS,
    RESERVED_BLOCK,
    RESERVED_PASS,
    SCOPE_ALLOWED,
    SCOPE_BLOCK,
    SCOPE_PASS,
    TWIN_ALLOWED,
    TWIN_CASES,
)
from kongming.sqlfw.guard import check

# ============ 1.1 / 1.2 对象恒等(不是值相等) ============


def test_reserved_constants_are_policy_objects() -> None:
    """防火墙规则与 Liannu 2.0 策略适配必须共用同一对象。"""
    from kongming.sqlfw import firewall, liannu_policy

    assert firewall.RESERVED_TABLE_PREFIXES is liannu_policy.RESERVED_TABLE_PREFIXES
    assert firewall.RESERVED_TABLE_NAMES is liannu_policy.RESERVED_TABLE_NAMES
    assert firewall.RESERVED_SCHEMA_NAMES is liannu_policy.RESERVED_SCHEMA_NAMES
    assert firewall._READONLY_ROOTS is liannu_policy.READONLY_ROOTS  # pyright: ignore[reportPrivateUsage]
    assert firewall._FORBIDDEN_FUNCS is liannu_policy.FORBIDDEN_FUNCS  # pyright: ignore[reportPrivateUsage]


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


def test_pass_cases() -> None:
    for sql in FW_PASS:
        v = check(sql)
        assert v.passed, f"{sql!r} 应放行,实际 {v!r}"


def test_block_cases() -> None:
    for sql, reason in FW_BLOCK:
        if not reason:
            continue  # 导出脚本专用用例,无前缀断言
        v = check(sql)
        assert not v.passed, f"{sql!r} 应拦截,实际 {v!r}"
        assert v.reason is not None and v.reason.startswith(reason), f"{sql!r} 原因 {v.reason}"


# ============ check_schema_scope:schema 维度白名单(sql-execution spec) ============

from kongming.sqlfw.guard import check_schema_scope  # noqa: E402

_ALLOWED = set(SCOPE_ALLOWED)


def test_schema_scope_pass_cases() -> None:
    for sql in SCOPE_PASS:
        v = check_schema_scope(sql, _ALLOWED)
        assert v.passed, f"{sql!r} 应放行,实际 {v!r}"


def test_schema_scope_block_cases() -> None:
    for sql, schema in SCOPE_BLOCK:
        v = check_schema_scope(sql, _ALLOWED)
        assert not v.passed, f"{sql!r} 应拦截,实际 {v!r}"
        assert v.reason is not None and schema in v.reason, f"{sql!r} 原因 {v.reason}"


def test_schema_scope_uppercase_tenant_key_no_twin_bypass() -> None:
    """白名单大小写精确:tenant_key 含大写时,未加引号引用被 PG 折叠为小写
    (tenant_Sakila→tenant_sakila),指向小写双胞胎 schema,不得误放行;
    大写 schema 只能加引号精确引用。"""
    allowed = set(TWIN_ALLOWED)
    assert check_schema_scope(TWIN_CASES[0], allowed).passed
    assert not check_schema_scope(TWIN_CASES[1], allowed).passed
    assert not check_schema_scope(TWIN_CASES[2], allowed).passed


# ============ 禁止读取 public 平台保留表 ============

from kongming.sqlfw.guard import check_reserved_tables  # noqa: E402


def test_reserved_tables_blocked() -> None:
    for sql in RESERVED_BLOCK:
        v = check_reserved_tables(sql)
        assert not v.passed, f"{sql!r} 应拦截,实际放行"
        assert v.reason is not None and v.reason.startswith("RESERVED_TABLE")


def test_reserved_tables_pass_cases() -> None:
    for sql in RESERVED_PASS:
        v = check_reserved_tables(sql)
        assert v.passed, f"{sql!r} 应放行,实际 {v!r}"

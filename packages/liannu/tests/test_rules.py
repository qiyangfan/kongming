"""规则判定测试:与消费方 kongming 内置测试资产同源(一比一移植的自证)。"""

import pytest

from liannu import GuardArtifact, parse
from liannu.rules import RESERVED_TABLE_NAMES, RESERVED_TABLE_PREFIXES

PASS_CASES = [
    "SELECT * FROM customer",
    "SELECT c.name, COUNT(r.id) FROM customer c "
    "JOIN rental r ON c.id = r.customer_id GROUP BY c.name",
    "SELECT 1",
    "SELECT * FROM (SELECT * FROM customer) t",
    "SELECT * FROM customer UNION SELECT * FROM customer",
    "WITH top AS (SELECT id FROM film LIMIT 5) SELECT * FROM top",
]

BLOCK_CASES = [
    ("DELETE FROM customer WHERE id = 1", "BLOCKED"),
    ("UPDATE customer SET name = 'x'", "BLOCKED"),
    ("INSERT INTO customer VALUES (1)", "BLOCKED"),
    ("DROP TABLE customer", "BLOCKED"),
    ("CREATE TABLE t (id int)", "BLOCKED"),
    ("ALTER TABLE customer ADD COLUMN x int", "BLOCKED"),
    ("TRUNCATE TABLE customer", "BLOCKED"),
    ("GRANT SELECT ON customer TO public", "BLOCKED"),
    ("SELECT 1; DROP TABLE customer", "BLOCKED"),  # 多语句藏 DDL
    ("SELECT * INTO t2 FROM customer", "BLOCKED_INTO"),
    ("WITH s AS (SELECT * FROM customer) SELECT * INTO t2 FROM s", "BLOCKED_INTO"),
    ("WITH gone AS (DELETE FROM customer RETURNING *) SELECT * FROM gone", "BLOCKED"),
    ("SELECT FROM WHERE", "PARSE_ERROR"),
    ("", "EMPTY"),
    ("SELECT * FROM goods WHERE name ILIKE '%连弩", "PARSE_ERROR"),  # TokenError 族
]


NESTED_WRITE_CASES = [
    # 派生表 / 表达式子查询位置的嵌套写与 SELECT INTO(全树遍历回归,内置全拦)
    ("SELECT * FROM (SELECT 1 INTO t2) d", "BLOCKED_INTO"),
    ("SELECT (SELECT 1 INTO t2)", "BLOCKED_INTO"),
    ("SELECT 1 WHERE EXISTS (SELECT 1 INTO t2)", "BLOCKED_INTO"),
    ("SELECT coalesce((SELECT 1 INTO t2), 1)", "BLOCKED_INTO"),
    ("SELECT * FROM (DELETE FROM t RETURNING *) d", "BLOCKED_NODE"),
    ("SELECT * FROM t JOIN (DELETE FROM t2 RETURNING *) d ON true", "BLOCKED_NODE"),
    ("SELECT * FROM LATERAL (DELETE FROM t RETURNING *) d", "BLOCKED_NODE"),
    ("SELECT 1 UNION ALL SELECT * FROM (DELETE FROM t RETURNING *) d", "BLOCKED_NODE"),
    (
        "SELECT * FROM (WITH w AS (INSERT INTO t VALUES (1) RETURNING *) SELECT * FROM w) d",
        "BLOCKED_NODE",
    ),
    # MERGE 是第四种数据修改查询体:藏在 CTE、派生表、表达式子查询里同样拦截
    (
        "WITH c AS (MERGE INTO u USING s ON u.id = s.id "
        "WHEN MATCHED THEN UPDATE SET a = s.a RETURNING *) SELECT * FROM c",
        "BLOCKED_NODE",
    ),
    (
        "WITH a AS (SELECT 1 AS x), c AS (MERGE INTO u USING s ON true "
        "WHEN MATCHED THEN DO NOTHING) SELECT * FROM a",
        "BLOCKED_NODE",
    ),
    (
        "SELECT * FROM (WITH c AS (MERGE INTO u USING s ON true "
        "WHEN MATCHED THEN DO NOTHING) SELECT * FROM c) d",
        "BLOCKED_NODE",
    ),
    (
        "SELECT * FROM t WHERE EXISTS (WITH c AS (MERGE INTO u USING s ON true "
        "WHEN MATCHED THEN DO NOTHING) SELECT * FROM c)",
        "BLOCKED_NODE",
    ),
    (
        "SELECT coalesce((WITH c AS (MERGE INTO u USING s ON true "
        "WHEN MATCHED THEN DO NOTHING) SELECT 1 FROM c), 1)",
        "BLOCKED_NODE",
    ),
    # EXISTS / IN 子查询里的写节点(含直接包裹的写语句):同样拦截
    (
        "SELECT * FROM t WHERE EXISTS (WITH c AS (DELETE FROM t RETURNING *) SELECT * FROM c)",
        "BLOCKED_NODE",
    ),
    (
        "SELECT * FROM t WHERE a IN (WITH c AS (DELETE FROM t RETURNING *) SELECT a FROM c)",
        "BLOCKED_NODE",
    ),
    (
        "SELECT * FROM t WHERE EXISTS (WITH c AS (INSERT INTO t VALUES (1) RETURNING *) "
        "SELECT * FROM c)",
        "BLOCKED_NODE",
    ),
    ("SELECT * FROM t WHERE EXISTS (DELETE FROM t RETURNING *)", "BLOCKED_NODE"),
    ("SELECT * FROM t WHERE a IN (DELETE FROM t RETURNING *)", "BLOCKED_NODE"),
    # 派生表内的保留 CTE 遮蔽(CTE 遍历同样不能只看顶层)
    ("SELECT * FROM (WITH sys_x AS (SELECT 1) SELECT * FROM sys_x) d", "RESERVED_TABLE"),
]


def test_nested_write_and_into_full_tree() -> None:
    """嵌套写/SELECT INTO/保留 CTE 在派生表与表达式子查询位置同样拦截(全树遍历)。"""
    for sql, reason in NESTED_WRITE_CASES:
        v = (
            parse(sql).check_firewall()
            if reason != "RESERVED_TABLE"
            else parse(sql).check_reserved_tables()
        )
        assert not v.passed, f"{sql!r} 应拦截,实际放行"
        assert (v.reason or "").startswith(reason), f"{sql!r} 原因 {v.reason!r} 应以 {reason} 开头"


def test_parenthesized_data_modifying_root_blocked() -> None:
    """括号包裹的数据修改语句(合法 PG 形态):根分类不得因外层括号放行。"""
    art = parse("(DELETE FROM goods RETURNING 1)")
    assert art.validate_roots()[1] == "Delete", art.validate_roots()
    v = art.check_firewall()
    assert not v.passed and (v.reason or "").startswith("BLOCKED_ROOT")


def test_parenthesized_merge_root_blocked() -> None:
    """括号包裹的 MERGE 整条语句:根分类不得把它当成只读 Subquery 放行。"""
    art = parse("(MERGE INTO u USING s ON u.id = s.id WHEN MATCHED THEN DO NOTHING)")
    assert art.validate_roots()[1] == "Merge", art.validate_roots()
    v = art.check_firewall()
    assert not v.passed and (v.reason or "") == "BLOCKED_ROOT: Merge"


def test_max_depth_boundary_values() -> None:
    """非法 max_depth 值不抛异常:负数直接受控拒绝,天文数字等价不设限(旧版语义)。"""
    art = parse("SELECT 1", max_depth=-1)
    assert art.depth_exceeded
    assert (art.depth_reason or "").startswith("DEPTH_EXCEEDED")
    big = parse("SELECT " + " + ".join(["1"] * 300), max_depth=10**30)
    assert not big.depth_exceeded and big.check_firewall().passed


def test_unsupported_dialect_rejected() -> None:
    """方言只支持 postgres:其他方言显式报错,不静默按 PG 处理。"""
    with pytest.raises(ValueError, match="postgres"):
        GuardArtifact.parse("SELECT 1", dialect="mysql")


def test_double_trailing_semicolon_is_empty_statement() -> None:
    """双末尾分号(;)是内部空段形态:内置判 EMPTY_STATEMENT,引擎对齐。"""
    v = parse("SELECT 1;;").check_firewall()
    assert not v.passed and (v.reason or "") == "EMPTY_STATEMENT"
    # 单个末尾分号仍正常放行
    assert parse("SELECT 1;").check_firewall().passed


def test_firewall_pass_cases() -> None:
    for sql in PASS_CASES:
        v = parse(sql).check_firewall()
        assert v.passed, f"{sql!r} 应放行,实际 {v!r}"


def test_firewall_block_cases() -> None:
    for sql, reason in BLOCK_CASES:
        v = parse(sql).check_firewall()
        assert not v.passed, f"{sql!r} 应拦截,实际 {v!r}"
        assert v.reason is not None and v.reason.startswith(reason), f"{sql!r} 原因 {v.reason}"


def test_root_kind_parity() -> None:
    """Python READONLY_ROOTS 与原生 RootKind 口径钉样:三根放行,
    Except/Intersect/Minus 一律 Blocked,防两处表达漂移。"""
    for sql in ("SELECT 1", "SELECT 1 UNION SELECT 2", "SELECT * FROM (SELECT 1) t"):
        v = parse(sql).check_firewall()
        assert v.passed, f"{sql!r} 应放行(根类型白名单),实际 {v!r}"
    for op, name in (("EXCEPT", "Except"), ("INTERSECT", "Intersect"), ("MINUS", "Except")):
        sql = f"SELECT 1 {op} SELECT 2"
        v = parse(sql).check_firewall()
        assert not v.passed, f"{sql!r} 应拦截(非只读根),实际 {v!r}"
        assert v.reason is not None and v.reason == f"BLOCKED_ROOT: {name}", (
            f"{sql!r} 原因 {v.reason}"
        )


def test_forbidden_functions() -> None:
    for sql in (
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_read_binary_file('x')",
        "SELECT * FROM pg_ls_dir('/data')",
        "SELECT pg_sleep(60)",
        "SELECT set_config('log_statement','all',false)",
        "SELECT lo_import('/etc/passwd')",
        "SELECT id FROM goods WHERE name = (SELECT pg_read_file('x'))",
    ):
        v = parse(sql).check_firewall()
        assert not v.passed and (v.reason or "").startswith("FORBIDDEN_FUNC"), sql


def test_benign_functions_pass() -> None:
    for sql in (
        "SELECT count(*), max(price) FROM goods",
        "SELECT date_trunc('month', created_at) FROM goods",
        "SELECT current_setting('search_path')",
        "SELECT * FROM generate_series(1, 3)",
        "SELECT coalesce(name, 'n/a') FROM goods",
    ):
        v = parse(sql).check_firewall()
        assert v.passed, f"{sql!r} 应放行,实际 {v!r}"


# ============ schema 作用域 ============

_ALLOWED = {"tenant_ita", "public"}

SCOPE_PASS = [
    "SELECT * FROM goods",
    "SELECT * FROM public.goods",
    "SELECT * FROM tenant_ita.goods",
    "SELECT * FROM PUBLIC.goods",
    "SELECT * FROM Tenant_Ita.goods",
    'SELECT * FROM "tenant_ita".goods',
    "WITH x AS (SELECT 1) SELECT * FROM x",
    "SELECT * FROM generate_series(1, 5)",
    "SELECT * FROM tenant_ita.goods g JOIN public.t t ON g.id = t.id",
]

SCOPE_BLOCK = [
    ("SELECT * FROM tenant_itb.goods", "tenant_itb"),
    ("SELECT * FROM pg_catalog.pg_tables", "pg_catalog"),
    ("SELECT * FROM information_schema.columns", "information_schema"),
    ("SELECT * FROM other_db.tenant_ita.goods", "other_db"),
    ('SELECT * FROM "Tenant_Ita".goods', "Tenant_Ita"),
    ("SELECT * FROM goods g JOIN tenant_itb.orders o ON g.id = o.id", "tenant_itb"),
    ("SELECT * FROM (SELECT * FROM tenant_itb.goods) t", "tenant_itb"),
]


def test_schema_scope_cases() -> None:
    for sql in SCOPE_PASS:
        v = parse(sql).check_schema_scope(_ALLOWED)
        assert v.passed, f"{sql!r} 应放行,实际 {v!r}"
    for sql, schema in SCOPE_BLOCK:
        v = parse(sql).check_schema_scope(_ALLOWED)
        assert not v.passed and schema in (v.reason or ""), f"{sql!r} 原因 {v.reason}"


def test_schema_scope_uppercase_twin_no_bypass() -> None:
    allowed = {"tenant_Sakila", "public"}
    assert parse('SELECT * FROM "tenant_Sakila".goods').check_schema_scope(allowed).passed
    assert not parse("SELECT * FROM tenant_sakila.goods").check_schema_scope(allowed).passed
    assert not parse("SELECT * FROM tenant_Sakila.goods").check_schema_scope(allowed).passed


# ============ 保留表拒读 ============

RESERVED_BLOCK = [
    "SELECT username, password_hash FROM sys_user",
    "SELECT * FROM public.sys_user",
    "SELECT * FROM SYS_USER",
    "SELECT * FROM chat_message",
    "SELECT * FROM user_identities",
    "SELECT * FROM alembic_version",
    "SELECT content FROM user_memory",
    "SELECT * FROM public.user_memory",
    "WITH m AS (SELECT content FROM public.user_memory) SELECT * FROM m",
    "SELECT * FROM tenant_default.goods g JOIN user_memory u ON true",
    "SELECT * FROM tenant_default.goods g JOIN sys_user u ON true",
    "WITH sys_user AS (SELECT password_hash FROM public.sys_user) SELECT * FROM sys_user",
    "WITH g AS (SELECT password_hash FROM public.sys_user) SELECT * FROM g",
    "WITH sys_x AS (SELECT 1) SELECT * FROM sys_x",
    "SELECT question, sql_text FROM rag.query_history",
    "SELECT * FROM rag.table_descriptions",
    'SELECT * FROM "rag".query_history',
    "WITH g AS (SELECT * FROM rag.query_history) SELECT * FROM g",
    "SELECT * FROM tenant_default.goods g JOIN rag.table_descriptions t ON true",
]

RESERVED_PASS = [
    "SELECT id, name FROM goods",
    "SELECT * FROM tenant_default.goods",
    "WITH g AS (SELECT 1) SELECT * FROM g",
    "WITH top5 AS (SELECT id FROM goods LIMIT 5) SELECT * FROM top5",
    "SELECT * FROM generate_series(1, 3)",
    "SELECT * FROM tenant_default.query_history",  # 业务库中的同名表不应被拦截
    "SELECT * FROM tenant_sakila.table_descriptions",
]


def test_reserved_tables_cases() -> None:
    for sql in RESERVED_BLOCK:
        v = parse(sql).check_reserved_tables()
        assert not v.passed, f"{sql!r} 应拦截,实际放行"
        assert (v.reason or "").startswith("RESERVED_TABLE")
    for sql in RESERVED_PASS:
        v = parse(sql).check_reserved_tables()
        assert v.passed, f"{sql!r} 应放行,实际 {v!r}"


def test_reserved_list_is_authoritative_members() -> None:
    """清单成员收编 skill_/user_prefs(与 api 历史拦截行为对齐)。"""
    from liannu import rules

    assert "skill_" in rules.RESERVED_TABLE_PREFIXES
    assert "user_prefs" in rules.RESERVED_TABLE_NAMES
    assert "sys_" in rules.RESERVED_TABLE_PREFIXES
    assert "chat_" in rules.RESERVED_TABLE_PREFIXES


def test_reserved_names_cover_platform_output_tables() -> None:
    """纵深:平台产出表(judge_*/report 族)任何路径形态按名拒读——
    动态源误指平台库时 scope 白名单(public)拦不住,名单是最后一道。"""
    assert "judge_" in RESERVED_TABLE_PREFIXES
    for name in ("report", "report_section", "report_version"):
        assert name in RESERVED_TABLE_NAMES


@pytest.mark.parametrize(
    "sql",
    [
        "WITH query_history AS (SELECT 1) SELECT * FROM rag.query_history",
        "WITH t AS (SELECT 1) SELECT * FROM rag.table_descriptions",
    ],
)
def test_reserved_schema_not_bypassed_by_cte(sql: str) -> None:
    assert not GuardArtifact.parse(sql).check_reserved_tables().passed

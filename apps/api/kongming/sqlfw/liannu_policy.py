"""Kongming SQL 防火墙在 Liannu 2.0 中使用的策略单源。"""

from __future__ import annotations

from typing import Any

from sqlglot import exp

READONLY_ROOTS = (exp.Select, exp.Union, exp.Subquery)
RESERVED_TABLE_PREFIXES = ("sys_", "chat_", "skill_", "judge_")
RESERVED_TABLE_NAMES = frozenset(
    {
        "alembic_version",
        "user_identities",
        "user_memory",
        "user_prefs",
        "report",
        "report_section",
        "report_version",
    }
)
RESERVED_SCHEMA_NAMES = frozenset({"rag"})
FORBIDDEN_FUNCS = frozenset(
    {
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_ls_logdir",
        "pg_ls_waldir",
        "pg_stat_file",
        "lo_import",
        "lo_export",
        "set_config",
        "pg_sleep",
        "dblink",
        "dblink_connect",
    }
)


def firewall_policy_doc() -> dict[str, Any]:
    """返回只读防火墙与危险函数策略，不包含独立的保留对象检查。"""
    return {
        "use_dialect_defaults": False,
        "forbidden_functions": sorted(FORBIDDEN_FUNCS),
    }


def reserved_policy_doc() -> dict[str, Any]:
    """返回只检查 Kongming 保留对象的策略文档。"""
    return {
        "use_dialect_defaults": False,
        "reserved_table_prefixes": list(RESERVED_TABLE_PREFIXES),
        "reserved_table_names": sorted(RESERVED_TABLE_NAMES),
        "reserved_schemas": sorted(RESERVED_SCHEMA_NAMES),
    }


def schema_policy_doc(allowed_schemas: set[str]) -> dict[str, Any]:
    """返回只检查显式 schema 范围的策略文档。"""
    return {
        "use_dialect_defaults": False,
        "allowed_schemas": sorted(allowed_schemas),
    }

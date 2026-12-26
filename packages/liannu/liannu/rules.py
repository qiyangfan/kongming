"""防火墙判定规则——保留表/只读根/危险函数清单的**唯一定义处**。

原则:AST 白名单而非正则黑名单。引擎判定(原生核心)经门面注入消费本清单,
消费方(kongming sqlfw / agent sqlguard)一律 import 本模块常量,
禁止第二处字面值定义(对象恒等断言守护,见 test_reserved_single_source)。
"""

from sqlglot import exp

# 允许的读语句类型(SELECT 系);任何写/DDL/事务控制一律 BLOCK。
# 这里保留 sqlglot 类元组:消费方内置权威路径用 isinstance 判定 sqlglot AST。
# 注意:该集合与原生核心 src/model.rs 的 RootKind(Select/Union/Subquery/Blocked)
# 是同一口径的两处表达,增删根类型时必须两处同步(测试见 test_root_kind_parity)。
READONLY_ROOTS = (exp.Select, exp.Union, exp.Subquery)

# 控制面保留表(前缀 + 精确名双形态;按未加引号即折叠小写的 PG 语义,一律小写比对)。
# skill_/user_prefs 与 api 历史实际拦截行为对齐,不放宽不收紧。
RESERVED_TABLE_PREFIXES = ("sys_", "chat_", "skill_", "judge_")
RESERVED_TABLE_NAMES = frozenset(
    {
        "alembic_version",
        "user_identities",
        "user_memory",
        "user_prefs",
        # 平台级产出表不设租户语义,任何路径形态按名拒读(知识/执行双闸兜底)
        "report",
        "report_section",
        "report_version",
    }
)

# 保留 schema:显式限定名(rag.query_history)不受 search_path 约束,按 schema 段拒
RESERVED_SCHEMA_NAMES = frozenset({"rag"})

# 危险函数拒用(服务器文件/系统操作/资源滥用);只读系统函数不在列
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

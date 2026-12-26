"""SQL 防火墙评测用例语料单源:测试(test_sqlfw_firewall)与对拍基线导出脚本
(export_sqlguard_fixtures)共用同一份清单,防两处漂移。

清单以测试视角组织:PASS/期望放行,BLOCK/期望拦截。导出脚本把两者统一喂给
内置实现现算期望,测试按 reason 前缀断言;两消费方各取所需,不改判汤。"""

FW_PASS = [
    "SELECT * FROM customer",
    "SELECT c.name, COUNT(r.id) FROM customer c "
    "JOIN rental r ON c.id = r.customer_id GROUP BY c.name",
    "SELECT 1",
    "SELECT * FROM (SELECT * FROM customer) t",
    "SELECT * FROM customer UNION SELECT * FROM customer",
    "WITH top AS (SELECT id FROM film LIMIT 5) SELECT * FROM top",
]

# (sql, 期望 reason 前缀);导出脚本忽略前缀,测试断言用
FW_BLOCK = [
    # (sql, reason 片段)
    ("DELETE FROM customer WHERE id = 1", "BLOCKED"),
    ("UPDATE customer SET name = 'x'", "BLOCKED"),
    ("INSERT INTO customer VALUES (1)", "BLOCKED"),
    ("DROP TABLE customer", "BLOCKED"),
    ("CREATE TABLE t (id int)", "BLOCKED"),
    ("ALTER TABLE customer ADD COLUMN x int", "BLOCKED"),
    ("TRUNCATE TABLE customer", "BLOCKED"),
    ("GRANT SELECT ON customer TO public", "BLOCKED"),
    # 多语句藏 DDL
    ("SELECT 1; DROP TABLE customer", "BLOCKED"),
    # SELECT INTO 是建表写操作(Select 根也拦)
    ("SELECT * INTO t2 FROM customer", "BLOCKED_INTO"),
    ("WITH s AS (SELECT * FROM customer) SELECT * INTO t2 FROM s", "BLOCKED_INTO"),
    # 数据修改 CTE(PG 支持,AST 内必命中 Delete 节点)
    ("WITH gone AS (DELETE FROM customer RETURNING *) SELECT * FROM gone", "BLOCKED"),
    # 语法错误
    ("SELECT FROM WHERE", "PARSE_ERROR"),
    ("", "EMPTY"),
    # 以下两条仅导出脚本消费(冻结引擎行为),测试不按前缀断言
    ("SELECT * FROM goods WHERE name ILIKE '%连弩", ""),
    ("SELECT 1;", ""),
]

SCOPE_ALLOWED = ["tenant_ita", "public"]

SCOPE_PASS = [
    "SELECT * FROM goods",  # 未限定(search_path 约束)
    "SELECT * FROM public.goods",  # public 放行
    "SELECT * FROM tenant_ita.goods",  # 本租户
    "SELECT * FROM PUBLIC.goods",  # 未加引号折叠小写 → public
    "SELECT * FROM Tenant_Ita.goods",  # 未加引号折叠 → tenant_ita 命中
    'SELECT * FROM "tenant_ita".goods',  # 加引号精确命中
    "WITH x AS (SELECT 1) SELECT * FROM x",  # CTE 名引用
    "SELECT * FROM generate_series(1, 5)",  # 表函数(无名节点)
    "SELECT * FROM tenant_ita.goods g JOIN public.t t ON g.id = t.id",
]

# (sql, 期望命中的 schema 片段)
SCOPE_BLOCK = [
    ("SELECT * FROM tenant_itb.goods", "tenant_itb"),  # 跨租户
    ("SELECT * FROM pg_catalog.pg_tables", "pg_catalog"),
    ("SELECT * FROM information_schema.columns", "information_schema"),
    ("SELECT * FROM other_db.tenant_ita.goods", "other_db"),  # 三段式 catalog
    ('SELECT * FROM "Tenant_Ita".goods', "Tenant_Ita"),  # 加引号大小写敏感,不命中
    ("SELECT * FROM goods g JOIN tenant_itb.orders o ON g.id = o.id", "tenant_itb"),
    ("SELECT * FROM (SELECT * FROM tenant_itb.goods) t", "tenant_itb"),  # 子查询内也拦
]

TWIN_ALLOWED = ["tenant_Sakila", "public"]
TWIN_CASES = [
    'SELECT * FROM "tenant_Sakila".goods',
    "SELECT * FROM tenant_sakila.goods",
    "SELECT * FROM tenant_Sakila.goods",
]

RESERVED_BLOCK = [
    "SELECT username, password_hash FROM sys_user",  # 裸名(search_path 落 public)
    "SELECT * FROM public.sys_user",  # 显式 public 限定
    "SELECT * FROM SYS_USER",  # 大小写变体(折叠语义)
    "SELECT * FROM chat_message",  # 对话表
    "SELECT * FROM user_identities",  # 联邦身份
    "SELECT * FROM alembic_version",  # 迁移版本
    # user_memory 归属列 user_id 非 create_by,
    # datascope SELF/DEPT 降级不过滤,保留表拒读是唯一防线
    "SELECT content FROM user_memory",  # 裸名
    "SELECT * FROM public.user_memory",  # 显式限定
    "WITH m AS (SELECT content FROM public.user_memory) SELECT * FROM m",  # CTE 遮蔽
    "SELECT * FROM tenant_default.goods g JOIN user_memory u ON true",  # JOIN 夹带
    # user_prefs 闭合偏好表同理收编保留表
    "SELECT prefs FROM user_prefs",
    "SELECT * FROM public.user_prefs",
    "WITH p AS (SELECT * FROM public.user_prefs) SELECT * FROM p",
    "SELECT * FROM tenant_default.goods g JOIN user_prefs p ON true",
    "SELECT * FROM tenant_default.goods g JOIN sys_user u ON true",  #  JOIN 夹带
    # CTE 遮蔽形态(绕过):体内限定名引用不得被 CTE 豁免吞掉
    "WITH sys_user AS (SELECT password_hash FROM public.sys_user) SELECT * FROM sys_user",
    "WITH g AS (SELECT password_hash FROM public.sys_user) SELECT * FROM g",
    "WITH sys_x AS (SELECT 1) SELECT * FROM sys_x",  # 保留名 CTE 别名本身即拒
    # rag 知识两表:显式 schema 限定名,search_path 管不了
    "SELECT question, sql_text FROM rag.query_history",
    "SELECT * FROM rag.table_descriptions",
    'SELECT * FROM "rag".query_history',  # 引号限定形态(小写等价)
    "WITH g AS (SELECT * FROM rag.query_history) SELECT * FROM g",  # CTE 体内限定名
    "SELECT * FROM tenant_default.goods g JOIN rag.table_descriptions t ON true",  # JOIN 夹带
    # 以下两条仅导出脚本消费,测试不重复
    "SELECT * FROM SYS_USER WHERE 1=1",
    "WITH x AS (SELECT content FROM user_memory) SELECT * FROM x",
]

RESERVED_PASS = [
    "SELECT id, name FROM goods",
    "SELECT * FROM tenant_default.goods",
    "WITH g AS (SELECT 1) SELECT * FROM g",  # 非保留 CTE 名引用,放行
    "WITH top5 AS (SELECT id FROM goods LIMIT 5) SELECT * FROM top5",
    "SELECT * FROM generate_series(1, 3)",  # 表函数无名节点
    "SELECT * FROM tenant_default.query_history",  # 业务库同名表(显式非 rag schema)
    "SELECT * FROM tenant_sakila.table_descriptions",
]

REWRITE_SQLS = [
    "SELECT mark FROM customer",
    "SELECT * FROM customer",
    "SELECT * FROM customer c WHERE c.id > 1",
    "SELECT c.name, COUNT(r.id) FROM customer c "
    "JOIN rental r ON c.id = r.customer_id GROUP BY c.name",
    "SELECT c.name FROM customer c WHERE c.id IN (SELECT customer_id FROM rental WHERE id > 10)",
    "SELECT 1 UNION SELECT 2",  # 取不到主表:改写跳过形态
    "SELECT 1;",
]

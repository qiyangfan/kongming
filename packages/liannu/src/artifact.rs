//! 单遍解析产物:深度预扫描 → sqlparser 一次解析 → 全部校验与改写复用同一产物。
//!
//! 解析门语义与内置实现对齐:
//! - 括号深度预扫描超限:不进解析,受控拒绝(DEPTH_EXCEEDED);
//! - 解析失败:语法类拒绝(PARSE_ERROR);
//! - 预扫描放行的括号外深链:AST 深度上限兜底,同样收敛 DEPTH_EXCEEDED
//!   (原生解析无 RecursionError 形态,显式上限取代运行时爆栈兜底);
//! - 多语句中的空段(;;)与内置 statements 含 None 同语义(EMPTY_STATEMENT)。

use std::collections::HashSet;
use std::sync::Arc;

use sqlparser::ast::Statement;
use sqlparser::dialect::PostgreSqlDialect;
use sqlparser::parser::Parser;

use crate::depth::{has_internal_empty_segment, max_paren_depth};
use crate::model::{ast_max_depth, classify_root, RulesConsts};
use crate::rewrite;
use crate::rules;

pub struct ParsedArtifact {
    pub sql: String,
    pub dialect: String,
    pub max_depth: i64,
    pub depth_exceeded: bool,
    pub depth_reason: Option<String>,
    pub parse_error: Option<String>,
    pub statements: Option<Vec<Statement>>,
    pub has_empty_segment: bool,
    pub consts: Arc<RulesConsts>,
}

impl ParsedArtifact {
    /// 统一构造:parse 的四条返回路径(括号超限/解析失败/AST 超限/成功)都经此收敛。
    #[allow(clippy::too_many_arguments)]
    fn new(
        sql: &str,
        dialect: &str,
        max_depth: i64,
        consts: Arc<RulesConsts>,
        depth_exceeded: bool,
        depth_reason: Option<String>,
        parse_error: Option<String>,
        statements: Option<Vec<Statement>>,
        has_empty_segment: bool,
    ) -> Self {
        Self {
            sql: sql.to_string(),
            dialect: dialect.to_string(),
            max_depth,
            depth_exceeded,
            depth_reason,
            parse_error,
            statements,
            has_empty_segment,
            consts,
        }
    }

    /// 单遍解析入口:深度预扫描 → sqlparser 一次解析 → AST 深度兜底。
    pub fn parse(sql: &str, dialect: &str, max_depth: i64, consts: Arc<RulesConsts>) -> Self {
        let paren_depth = max_paren_depth(sql);
        if paren_depth as i64 > max_depth {
            return Self::new(
                sql,
                dialect,
                max_depth,
                consts,
                true,
                Some(format!(
                    "DEPTH_EXCEEDED: paren nesting depth {paren_depth} > max_depth {max_depth}"
                )),
                None,
                None,
                false,
            );
        }

        let parsed = Parser::parse_sql(&PostgreSqlDialect {}, sql);
        let statements = match parsed {
            Ok(list) => list,
            Err(e) => {
                let mut text = e.to_string();
                // sqlparser 报错带 "sql parser error: "/"tokenizer error: " 前缀,去掉归一
                for prefix in ["sql parser error: ", "tokenizer error: "] {
                    if let Some(rest) = text.strip_prefix(prefix) {
                        text = rest.to_string();
                    }
                }
                // 解析器自身递归上限:深嵌套受控拒绝契约(内置对应 RecursionError 兜底形态)
                let recursion = text.contains("recursion limit");
                return Self::new(
                    sql,
                    dialect,
                    max_depth,
                    consts,
                    recursion,
                    recursion.then(|| {
                        "DEPTH_EXCEEDED: parse recursion limit exceeded (parser deep nesting)"
                            .to_string()
                    }),
                    if recursion { None } else { Some(text) },
                    None,
                    false,
                );
            }
        };

        // AST 深度兜底:预扫描只看括号,括号外深链(算子链/函数嵌套)在此受控拒绝
        let ast_depth = statements.iter().map(ast_max_depth).max().unwrap_or(0);
        if ast_depth as i64 > max_depth {
            return Self::new(
                sql,
                dialect,
                max_depth,
                consts,
                true,
                Some(format!(
                    "DEPTH_EXCEEDED: AST nesting depth {ast_depth} > max_depth {max_depth}"
                )),
                None,
                None,
                false,
            );
        }

        let empty_segment = has_internal_empty_segment(sql);
        Self::new(
            sql,
            dialect,
            max_depth,
            consts,
            false,
            None,
            None,
            Some(statements),
            empty_segment,
        )
    }

    /// 首语句(空语句形态为 None,与内置 first_statement 语义对齐)。
    pub fn first_statement(&self) -> Option<&Statement> {
        self.statements.as_ref().and_then(|s| s.first())
    }

    /// 语句数(空段不计;与内置消费方「过滤 None 后计数」一致)。
    pub fn statement_count(&self) -> usize {
        self.statements.as_ref().map(|s| s.len()).unwrap_or(0)
    }

    /// 首语句根名(内置词表;空产物为 None)。
    pub fn first_root_name(&self) -> Option<String> {
        Some(classify_root(self.first_statement()?).name())
    }

    /// 首语句是否只读根(空产物为 None)。
    pub fn first_root_readonly(&self) -> Option<bool> {
        Some(classify_root(self.first_statement()?).readonly())
    }

    /// validate 用根语句三元组:(语句数, 首根名, 首根只读)。
    pub fn validate_roots(&self) -> (usize, Option<String>, Option<bool>) {
        (
            self.statement_count(),
            self.first_root_name(),
            self.first_root_readonly(),
        )
    }

    /// 防火墙判定。
    pub fn check_firewall(&self) -> (bool, Option<String>) {
        rules::check_firewall(self)
    }

    /// schema 白名单判定。
    pub fn check_schema_scope(&self, allowed: &HashSet<String>) -> (bool, Option<String>) {
        rules::check_schema_scope(self, allowed)
    }

    /// 保留表拒读判定。
    pub fn check_reserved_tables(&self) -> (bool, Option<String>) {
        rules::check_reserved_tables(self)
    }

    /// 最外层裸表引用;解析门未过/取不到均返 None。
    pub fn main_table_ref(&self) -> Option<(String, Option<String>)> {
        if self.depth_exceeded || self.parse_error.is_some() {
            return None;
        }
        rewrite::main_table(self.first_statement()).map(|(t, s, _)| (t, s))
    }

    /// 谓词 AND 进最外层 WHERE;产物 (SQL, 参数名列表)。解析门未过时 Err。
    pub fn apply_scope_filter(
        &self,
        filter_type: &str,
        column: Option<&str>,
        value_count: usize,
    ) -> Result<(String, Vec<String>), String> {
        if self.depth_exceeded {
            return Err(self
                .depth_reason
                .clone()
                .unwrap_or_else(|| "DEPTH_EXCEEDED".into()));
        }
        if let Some(e) = &self.parse_error {
            return Err(format!("PARSE_ERROR: {e}"));
        }
        let (sql, bound) = rewrite::apply_scope_filter(
            self.first_statement(),
            &self.sql,
            filter_type,
            column,
            value_count,
        )?;
        let names = (0..bound).map(|i| format!("km_ds_{i}")).collect();
        Ok((sql, names))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn consts() -> Arc<RulesConsts> {
        Arc::new(RulesConsts {
            reserved_prefixes: vec![
                "sys_".into(),
                "chat_".into(),
                "skill_".into(),
                "judge_".into(),
            ],
            reserved_names: vec![
                "alembic_version".into(),
                "user_identities".into(),
                "user_memory".into(),
                "user_prefs".into(),
                "report".into(),
                "report_section".into(),
                "report_version".into(),
            ],
            reserved_schemas: vec!["rag".into()],
            forbidden_funcs: vec![
                "pg_read_file".into(),
                "pg_read_binary_file".into(),
                "pg_ls_dir".into(),
                "pg_ls_logdir".into(),
                "pg_ls_waldir".into(),
                "pg_stat_file".into(),
                "lo_import".into(),
                "lo_export".into(),
                "set_config".into(),
                "pg_sleep".into(),
                "dblink".into(),
                "dblink_connect".into(),
            ],
        })
    }

    fn parse(sql: &str) -> ParsedArtifact {
        ParsedArtifact::parse(sql, "postgres", 32, consts())
    }

    #[test]
    fn firewall_pass_and_block() {
        for sql in [
            "SELECT * FROM customer",
            "SELECT c.name, COUNT(r.id) FROM customer c JOIN rental r ON c.id = r.customer_id GROUP BY c.name",
            "SELECT 1",
            "SELECT * FROM (SELECT * FROM customer) t",
            "SELECT * FROM customer UNION SELECT * FROM customer",
            "WITH top AS (SELECT id FROM film LIMIT 5) SELECT * FROM top",
        ] {
            let v = parse(sql).check_firewall();
            assert!(v.0, "{sql:?} 应放行,实际 {v:?}");
        }
        for (sql, reason) in [
            ("DELETE FROM customer WHERE id = 1", "BLOCKED"),
            ("UPDATE customer SET name = 'x'", "BLOCKED"),
            ("INSERT INTO customer VALUES (1)", "BLOCKED"),
            ("DROP TABLE customer", "BLOCKED"),
            ("CREATE TABLE t (id int)", "BLOCKED"),
            ("ALTER TABLE customer ADD COLUMN x int", "BLOCKED"),
            ("TRUNCATE TABLE customer", "BLOCKED"),
            ("GRANT SELECT ON customer TO public", "BLOCKED"),
            ("SELECT 1; DROP TABLE customer", "BLOCKED"),
            ("SELECT * INTO t2 FROM customer", "BLOCKED_INTO"),
            (
                "WITH s AS (SELECT * FROM customer) SELECT * INTO t2 FROM s",
                "BLOCKED_INTO",
            ),
            (
                "WITH gone AS (DELETE FROM customer RETURNING *) SELECT * FROM gone",
                "BLOCKED",
            ),
            ("SELECT FROM WHERE", "PARSE_ERROR"),
            ("", "EMPTY"),
            ("SELECT * FROM goods WHERE name ILIKE '%连弩", "PARSE_ERROR"),
        ] {
            let v = parse(sql).check_firewall();
            assert!(!v.0, "{sql:?} 应拦截,实际 {v:?}");
            let got = v.1.unwrap_or_default();
            assert!(
                got.starts_with(reason),
                "{sql:?} 原因 {got:?} 应以 {reason} 开头"
            );
        }
    }

    #[test]
    fn nested_merge_blocked() {
        // 对抗回归:MERGE 是第四种数据修改查询体,藏在任意深度都不得放行
        for (sql, reason) in [
            (
                "WITH c AS (MERGE INTO u USING s ON u.id = s.id WHEN MATCHED THEN UPDATE SET a = s.a RETURNING *) SELECT * FROM c",
                "BLOCKED_NODE: Merge",
            ),
            (
                "WITH a AS (SELECT 1 AS x), c AS (MERGE INTO u USING s ON true WHEN MATCHED THEN DO NOTHING) SELECT * FROM a",
                "BLOCKED_NODE: Merge",
            ),
            (
                "SELECT * FROM (WITH c AS (MERGE INTO u USING s ON true WHEN MATCHED THEN DO NOTHING) SELECT * FROM c) d",
                "BLOCKED_NODE: Merge",
            ),
            (
                "SELECT * FROM t WHERE EXISTS (WITH c AS (MERGE INTO u USING s ON true WHEN MATCHED THEN DO NOTHING) SELECT * FROM c)",
                "BLOCKED_NODE: Merge",
            ),
            (
                "SELECT coalesce((WITH c AS (MERGE INTO u USING s ON true WHEN MATCHED THEN DO NOTHING) SELECT 1 FROM c), 1)",
                "BLOCKED_NODE: Merge",
            ),
            (
                "(MERGE INTO u USING s ON u.id = s.id WHEN MATCHED THEN DO NOTHING)",
                "BLOCKED_ROOT: Merge",
            ),
        ] {
            let v = parse(sql).check_firewall();
            assert!(!v.0, "{sql:?} 应拦截,实际 {v:?}");
            assert_eq!(v.1.as_deref(), Some(reason), "{sql:?}");
        }
    }

    #[test]
    fn nested_write_in_exists_and_in_subquery_blocked() {
        // 对抗回归:EXISTS / IN 子查询也是子查询,藏在里面的写节点不得放行
        for (sql, reason) in [
            (
                "SELECT * FROM t WHERE EXISTS (WITH c AS (DELETE FROM t RETURNING *) SELECT * FROM c)",
                "BLOCKED_NODE: Delete",
            ),
            (
                "SELECT * FROM t WHERE a IN (WITH c AS (DELETE FROM t RETURNING *) SELECT a FROM c)",
                "BLOCKED_NODE: Delete",
            ),
            (
                "SELECT * FROM t WHERE EXISTS (WITH c AS (INSERT INTO t VALUES (1) RETURNING *) SELECT * FROM c)",
                "BLOCKED_NODE: Insert",
            ),
            (
                "SELECT * FROM t WHERE EXISTS (DELETE FROM t RETURNING *)",
                "BLOCKED_NODE: Delete",
            ),
            (
                "SELECT * FROM t WHERE a IN (DELETE FROM t RETURNING *)",
                "BLOCKED_NODE: Delete",
            ),
        ] {
            let v = parse(sql).check_firewall();
            assert!(!v.0, "{sql:?} 应拦截,实际 {v:?}");
            assert_eq!(v.1.as_deref(), Some(reason), "{sql:?}");
        }
    }

    #[test]
    fn forbidden_functions_blocked() {
        for sql in [
            "SELECT pg_read_file('/etc/passwd')",
            "SELECT pg_read_binary_file('x')",
            "SELECT * FROM pg_ls_dir('/data')",
            "SELECT pg_sleep(60)",
            "SELECT set_config('log_statement','all',false)",
            "SELECT lo_import('/etc/passwd')",
            "SELECT id FROM goods WHERE name = (SELECT pg_read_file('x'))",
        ] {
            let v = parse(sql).check_firewall();
            assert!(
                !v.0 && v.1.unwrap_or_default().starts_with("FORBIDDEN_FUNC"),
                "{sql:?}"
            );
        }
    }

    #[test]
    fn benign_functions_pass() {
        for sql in [
            "SELECT count(*), max(price) FROM goods",
            "SELECT date_trunc('month', created_at) FROM goods",
            "SELECT current_setting('search_path')",
            "SELECT * FROM generate_series(1, 3)",
            "SELECT coalesce(name, 'n/a') FROM goods",
        ] {
            assert!(parse(sql).check_firewall().0, "{sql:?} 应放行");
        }
    }

    #[test]
    fn schema_scope_cases() {
        let allowed: HashSet<String> = ["tenant_ita", "public"]
            .into_iter()
            .map(String::from)
            .collect();
        let pass = [
            "SELECT * FROM goods",
            "SELECT * FROM public.goods",
            "SELECT * FROM tenant_ita.goods",
            "SELECT * FROM PUBLIC.goods",
            "SELECT * FROM Tenant_Ita.goods",
            "SELECT * FROM \"tenant_ita\".goods",
            "WITH x AS (SELECT 1) SELECT * FROM x",
            "SELECT * FROM generate_series(1, 5)",
            "SELECT * FROM tenant_ita.goods g JOIN public.t t ON g.id = t.id",
        ];
        for sql in pass {
            assert!(parse(sql).check_schema_scope(&allowed).0, "{sql:?} 应放行");
        }
        for (sql, schema) in [
            ("SELECT * FROM tenant_itb.goods", "tenant_itb"),
            ("SELECT * FROM pg_catalog.pg_tables", "pg_catalog"),
            (
                "SELECT * FROM information_schema.columns",
                "information_schema",
            ),
            ("SELECT * FROM other_db.tenant_ita.goods", "other_db"),
            ("SELECT * FROM \"Tenant_Ita\".goods", "Tenant_Ita"),
            (
                "SELECT * FROM goods g JOIN tenant_itb.orders o ON g.id = o.id",
                "tenant_itb",
            ),
            (
                "SELECT * FROM (SELECT * FROM tenant_itb.goods) t",
                "tenant_itb",
            ),
        ] {
            let v = parse(sql).check_schema_scope(&allowed);
            assert!(!v.0 && v.1.unwrap_or_default().contains(schema), "{sql:?}");
        }
    }

    #[test]
    fn schema_scope_uppercase_twin_no_bypass() {
        let allowed: HashSet<String> = ["tenant_Sakila", "public"]
            .into_iter()
            .map(String::from)
            .collect();
        assert!(
            parse("SELECT * FROM \"tenant_Sakila\".goods")
                .check_schema_scope(&allowed)
                .0
        );
        assert!(
            !parse("SELECT * FROM tenant_sakila.goods")
                .check_schema_scope(&allowed)
                .0
        );
        assert!(
            !parse("SELECT * FROM tenant_Sakila.goods")
                .check_schema_scope(&allowed)
                .0
        );
    }

    #[test]
    fn reserved_tables_cases() {
        let block = [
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
            "SELECT * FROM \"rag\".query_history",
            "WITH g AS (SELECT * FROM rag.query_history) SELECT * FROM g",
            "SELECT * FROM tenant_default.goods g JOIN rag.table_descriptions t ON true",
        ];
        for sql in block {
            let v = parse(sql).check_reserved_tables();
            assert!(!v.0, "{sql:?} 应拦截");
            assert!(
                v.1.unwrap_or_default().starts_with("RESERVED_TABLE"),
                "{sql:?}"
            );
        }
        let pass = [
            "SELECT id, name FROM goods",
            "SELECT * FROM tenant_default.goods",
            "WITH g AS (SELECT 1) SELECT * FROM g",
            "WITH top5 AS (SELECT id FROM goods LIMIT 5) SELECT * FROM top5",
            "SELECT * FROM generate_series(1, 3)",
            "SELECT * FROM tenant_default.query_history",
            "SELECT * FROM tenant_sakila.table_descriptions",
        ];
        for sql in pass {
            assert!(parse(sql).check_reserved_tables().0, "{sql:?} 应放行");
        }
    }

    #[test]
    fn rewrite_matches_builtin_shapes() {
        let (sql, names) = parse("SELECT mark FROM customer")
            .apply_scope_filter("USER_EQ", Some("create_by"), 1)
            .unwrap();
        assert_eq!(
            sql,
            "SELECT mark FROM customer WHERE customer.create_by = :km_ds_0"
        );
        assert_eq!(names, vec!["km_ds_0"]);

        let (sql, names) = parse("SELECT mark FROM customer")
            .apply_scope_filter("DEPT_IN", Some("dept_id"), 2)
            .unwrap();
        assert_eq!(
            sql,
            "SELECT mark FROM customer WHERE customer.dept_id IN (:km_ds_0, :km_ds_1)"
        );
        assert_eq!(names, vec!["km_ds_0", "km_ds_1"]);

        // 基线冻结期望:别名显式 AS 形态
        let (sql, _) = parse("SELECT * FROM customer c WHERE c.id > 1")
            .apply_scope_filter("USER_EQ", Some("create_by"), 1)
            .unwrap();
        assert_eq!(
            sql,
            "SELECT * FROM customer AS c WHERE c.id > 1 AND c.create_by = :km_ds_0"
        );

        // 冻结期望:JOIN/GROUP BY 形态,谓词进最外层 WHERE
        let (sql, _) = parse(
            "SELECT c.name, COUNT(r.id) FROM customer c JOIN rental r ON c.id = r.customer_id GROUP BY c.name",
        )
        .apply_scope_filter("USER_EQ", Some("create_by"), 1)
        .unwrap();
        assert_eq!(
            sql,
            "SELECT c.name, COUNT(r.id) FROM customer AS c JOIN rental AS r ON c.id = r.customer_id WHERE c.create_by = :km_ds_0 GROUP BY c.name"
        );

        // 冻结期望:子查询原样保留,谓词在最外层
        let (sql, _) = parse(
            "SELECT c.name FROM customer c WHERE c.id IN (SELECT customer_id FROM rental WHERE id > 10)",
        )
        .apply_scope_filter("DEPT_IN", Some("dept_id"), 2)
        .unwrap();
        assert_eq!(
            sql,
            "SELECT c.name FROM customer AS c WHERE c.id IN (SELECT customer_id FROM rental WHERE id > 10) AND c.dept_id IN (:km_ds_0, :km_ds_1)"
        );

        // 取不到主表:原样返回
        let (sql, names) = parse("SELECT 1 UNION SELECT 2")
            .apply_scope_filter("USER_EQ", Some("create_by"), 1)
            .unwrap();
        assert_eq!(sql, "SELECT 1 UNION SELECT 2");
        assert!(names.is_empty());

        // 多语句尾分号:不可改写形态原样返回
        let (sql, _) = parse("SELECT 1;")
            .apply_scope_filter("USER_EQ", Some("create_by"), 1)
            .unwrap();
        assert_eq!(sql, "SELECT 1;");
    }

    #[test]
    fn apply_reuses_without_stacking() {
        let art = parse("SELECT mark FROM customer");
        let (a, _) = art
            .apply_scope_filter("USER_EQ", Some("create_by"), 1)
            .unwrap();
        let (b, _) = art
            .apply_scope_filter("USER_EQ", Some("create_by"), 1)
            .unwrap();
        assert_eq!(a, b);
        assert_eq!(a.matches("km_ds_").count(), 1);
    }

    #[test]
    fn depth_gates() {
        // 预扫描门:超限直接受控拒绝
        let sql = format!("{}t{}", "FROM (".repeat(40), ")".repeat(40));
        let art = ParsedArtifact::parse(&sql, "postgres", 8, consts());
        assert!(art.depth_exceeded);
        let v = art.check_firewall();
        assert!(!v.0 && v.1.unwrap_or_default().starts_with("DEPTH_EXCEEDED"));
        assert!(art.main_table_ref().is_none());

        // AST 深度兜底:括号外深链(预扫描放行)由显式上限受控拒绝
        let chain = format!("SELECT {}", vec!["1"; 300].join("+"));
        let art = ParsedArtifact::parse(&chain, "postgres", 200, consts());
        assert!(art.depth_exceeded, "括号外深链应由 AST 深度上限兜底");
        assert!(art
            .depth_reason
            .unwrap_or_default()
            .starts_with("DEPTH_EXCEEDED"));
    }

    #[test]
    fn empty_and_empty_segment_forms() {
        assert_eq!(
            parse("").check_firewall().1.as_deref(),
            Some("EMPTY_STATEMENT")
        );
        assert_eq!(
            parse(";").check_firewall().1.as_deref(),
            Some("EMPTY_STATEMENT")
        );
        // 内部空段:内置 statements 含 None → EMPTY_STATEMENT
        assert_eq!(
            parse("SELECT 1;; SELECT 2").check_firewall().1.as_deref(),
            Some("EMPTY_STATEMENT")
        );
        // 尾分号正常
        assert!(parse("SELECT 1;").check_firewall().0);
    }

    #[test]
    fn root_names_for_validate() {
        assert_eq!(
            parse("SELECT 1").first_root_name().as_deref(),
            Some("Select")
        );
        assert_eq!(
            parse("SELECT 1 UNION SELECT 2")
                .first_root_name()
                .as_deref(),
            Some("Union")
        );
        assert_eq!(
            parse("(SELECT 1)").first_root_name().as_deref(),
            Some("Subquery")
        );
        assert_eq!(
            parse("SELECT 1 EXCEPT SELECT 2")
                .first_root_name()
                .as_deref(),
            Some("Except")
        );
        assert_eq!(
            parse("SELECT 1 INTERSECT SELECT 2")
                .first_root_name()
                .as_deref(),
            Some("Intersect")
        );
        assert_eq!(
            parse("DELETE FROM t").first_root_name().as_deref(),
            Some("Delete")
        );
        assert_eq!(
            parse("DROP TABLE t").first_root_name().as_deref(),
            Some("Drop")
        );
        assert_eq!(
            parse("CREATE TABLE t (id int)")
                .first_root_name()
                .as_deref(),
            Some("Create")
        );
        assert_eq!(
            parse("ALTER TABLE t ADD c int")
                .first_root_name()
                .as_deref(),
            Some("Alter")
        );
        assert_eq!(
            parse("TRUNCATE TABLE t").first_root_name().as_deref(),
            Some("TruncateTable")
        );
        assert_eq!(
            parse("GRANT SELECT ON t TO public")
                .first_root_name()
                .as_deref(),
            Some("Grant")
        );
        assert_eq!(
            parse("UPDATE t SET x = 1").first_root_name().as_deref(),
            Some("Update")
        );
        assert_eq!(
            parse("INSERT INTO t VALUES (1)")
                .first_root_name()
                .as_deref(),
            Some("Insert")
        );
        assert_eq!(
            parse("MERGE INTO t USING s ON true WHEN MATCHED THEN DO NOTHING")
                .first_root_name()
                .as_deref(),
            Some("Merge")
        );
        assert_eq!(
            parse("VACUUM t").first_root_name().as_deref(),
            Some("Command")
        );
        assert_eq!(
            parse("EXPLAIN SELECT 1").first_root_name().as_deref(),
            Some("Command")
        );
        assert_eq!(
            parse("SET search_path TO public")
                .first_root_name()
                .as_deref(),
            Some("Set")
        );
        assert_eq!(parse("").first_root_name(), None);
    }
}

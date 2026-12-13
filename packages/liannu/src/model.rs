//! 语句根分类与 AST 遍历工具。
//!
//! 词表对齐消费方内置路径的 sqlglot 类名(影子对拍以此为键):
//! 只读根 Select/Union/Subquery,其余一律拒绝;未收录语句形态按
//! sqlglot 的兜底语义归为 Command。
//!
//! 遍历纪律:内置路径的 `find`/`find_all` 是全树扫描,判定所需的所有
//! Query/Select/TableFactor 必须全树覆盖。一律交给解析器的通用遍历器
//! (`Visitor`),钩子里只做分类或记录,不手工点名节点可能出现的位置——
//! 漏掉任何位置都会让嵌套写/SELECT INTO/CTE 遮蔽在该位置漏检(方向
//! 翻转向 fail-open)。第 1 代的双轨遍历(结构下钻 + 表达式子查询克隆)
//! 只认 `Expr::Subquery` 一种形态,藏在 EXISTS / IN 子查询里的写节点
//! 与 MERGE 查询体均被放行。查询体分类逐项点名解析器的全部种类,
//! 不用通配分支:解析器新增种类时编译失败。

use std::collections::HashSet;

use sqlparser::ast::{Query, Select, SetExpr, Statement, TableFactor, Visit, Visitor};

/// 判定用规则清单:唯一定义处在 Python 门面 `liannu.rules`,此处只持有注入副本。
#[derive(Clone, Default)]
pub struct RulesConsts {
    /// 保留表前缀(按小写比对)
    pub reserved_prefixes: Vec<String>,
    /// 保留表精确名(按小写比对)
    pub reserved_names: Vec<String>,
    /// 保留 schema(未加引号折叠小写比对,加引号精确比对)
    pub reserved_schemas: Vec<String>,
    /// 危险函数名(按小写比对)
    pub forbidden_funcs: Vec<String>,
}

/// 语句根分类:只读根(三种)或拒绝(携带内置词表名)。
#[derive(Debug, Clone, PartialEq)]
pub enum RootKind {
    Select,
    Union,
    Subquery,
    Blocked(String),
}

impl RootKind {
    pub fn readonly(&self) -> bool {
        matches!(
            self,
            RootKind::Select | RootKind::Union | RootKind::Subquery
        )
    }

    pub fn name(&self) -> String {
        match self {
            RootKind::Select => "Select".into(),
            RootKind::Union => "Union".into(),
            RootKind::Subquery => "Subquery".into(),
            RootKind::Blocked(n) => n.clone(),
        }
    }
}

fn root_from_query_body(body: &SetExpr) -> RootKind {
    match body {
        SetExpr::Select(_) => RootKind::Select,
        // 括号包裹的语句按括号内的查询体递归分类:(DELETE … RETURNING …)、(MERGE …)
        // 是合法 PG 形态,只看最外层括号会误判成只读 Subquery 放行;只读的括号查询
        // (多层括号、集合运算、TABLE 简写)整体按 Subquery 计
        SetExpr::Query(inner) => match root_from_query_body(&inner.body) {
            RootKind::Blocked(name) => RootKind::Blocked(name),
            _ => RootKind::Subquery,
        },
        SetExpr::SetOperation { op, .. } => match op {
            sqlparser::ast::SetOperator::Union => RootKind::Union,
            sqlparser::ast::SetOperator::Except | sqlparser::ast::SetOperator::Minus => {
                RootKind::Blocked("Except".into())
            }
            sqlparser::ast::SetOperator::Intersect => RootKind::Blocked("Intersect".into()),
        },
        SetExpr::Values(_) => RootKind::Blocked("Values".into()),
        SetExpr::Insert(_) => RootKind::Blocked("Insert".into()),
        SetExpr::Update(_) => RootKind::Blocked("Update".into()),
        SetExpr::Delete(_) => RootKind::Blocked("Delete".into()),
        SetExpr::Merge(_) => RootKind::Blocked("Merge".into()),
        // TABLE 简写不作只读根,与未建模形态同归 Command;同样逐项点名,
        // 解析器新增查询体种类时编译失败
        SetExpr::Table(_) => RootKind::Blocked("Command".into()),
    }
}

/// 语句根分类(sqlglot 词表)。
pub fn classify_root(stmt: &Statement) -> RootKind {
    match stmt {
        Statement::Query(q) => root_from_query_body(&q.body),
        Statement::Insert(_) => RootKind::Blocked("Insert".into()),
        Statement::Update { .. } => RootKind::Blocked("Update".into()),
        Statement::Delete(_) => RootKind::Blocked("Delete".into()),
        Statement::Merge { .. } => RootKind::Blocked("Merge".into()),
        Statement::CreateTable(_) => RootKind::Blocked("Create".into()),
        Statement::CreateView { .. } => RootKind::Blocked("Create".into()),
        Statement::CreateIndex { .. } => RootKind::Blocked("Create".into()),
        Statement::CreateSchema { .. } => RootKind::Blocked("Create".into()),
        Statement::Drop { .. } => RootKind::Blocked("Drop".into()),
        Statement::AlterTable { .. } => RootKind::Blocked("Alter".into()),
        Statement::Truncate(_) => RootKind::Blocked("TruncateTable".into()),
        Statement::Grant(_) => RootKind::Blocked("Grant".into()),
        Statement::Set(_) => RootKind::Blocked("Set".into()),
        // VACUUM/EXPLAIN/COPY 等未建模形态:sqlglot 兜底为 Command
        _ => RootKind::Blocked("Command".into()),
    }
}

// ── 判定用收集器 ────────────────────────────────────────────

/// 语句内是否存在 SELECT INTO(PG 建表写,任何嵌套位置都拦)。
pub fn find_select_into(stmt: &Statement) -> bool {
    struct IntoFinder {
        hit: bool,
    }
    impl Visitor for IntoFinder {
        type Break = ();
        fn pre_visit_select(&mut self, s: &Select) -> std::ops::ControlFlow<()> {
            if s.into.is_some() {
                self.hit = true;
            }
            std::ops::ControlFlow::Continue(())
        }
    }
    let mut f = IntoFinder { hit: false };
    let _ = stmt.visit(&mut f);
    f.hit
}

/// 查询体的数据修改类别。逐项点名解析器的全部查询体种类,不用通配分支:
/// 解析器新增种类时编译失败,不会被静默当作非写(第 1 代曾因此漏掉 Merge,
/// 藏在 WITH 子句、派生表、表达式子查询里的 MERGE 均被放行)。
fn dml_body_flag(body: &SetExpr) -> Option<&'static str> {
    match body {
        SetExpr::Insert(_) => Some("Insert"),
        SetExpr::Update(_) => Some("Update"),
        SetExpr::Delete(_) => Some("Delete"),
        SetExpr::Merge(_) => Some("Merge"),
        SetExpr::Select(_)
        | SetExpr::Query(_)
        | SetExpr::SetOperation { .. }
        | SetExpr::Table(_)
        | SetExpr::Values(_) => None,
    }
}

/// 语句内嵌套的写节点(数据修改 CTE/派生表/LATERAL/表达式子查询等任意位置);
/// 返回内置词表节点名。
///
/// 遍历交给解析器的通用遍历器:每到达一条查询就按查询体分类,不手工点名
/// 子查询可能出现的位置。
pub fn find_nested_write(stmt: &Statement) -> Option<&'static str> {
    struct NestedWriteFinder {
        hit: Option<&'static str>,
    }
    impl Visitor for NestedWriteFinder {
        type Break = ();
        fn pre_visit_query(&mut self, query: &Query) -> std::ops::ControlFlow<()> {
            // 先序遍历:先到的写节点即命中,命中后提前收工
            if let Some(kind) = dml_body_flag(&query.body) {
                self.hit = Some(kind);
                return std::ops::ControlFlow::Break(());
            }
            std::ops::ControlFlow::Continue(())
        }
    }
    let mut finder = NestedWriteFinder { hit: None };
    let _ = stmt.visit(&mut finder);
    finder.hit
}

/// 语句内全部 CTE 别名(小写折叠;含任意嵌套位置的 CTE)。
pub fn collect_cte_names(stmt: &Statement) -> HashSet<String> {
    struct CteNameCollector {
        out: HashSet<String>,
    }
    impl Visitor for CteNameCollector {
        type Break = ();
        fn pre_visit_query(&mut self, query: &Query) -> std::ops::ControlFlow<()> {
            if let Some(with) = &query.with {
                for cte in &with.cte_tables {
                    self.out.insert(cte.alias.name.value.to_lowercase());
                }
            }
            std::ops::ControlFlow::Continue(())
        }
    }
    let mut collector = CteNameCollector {
        out: HashSet::new(),
    };
    let _ = stmt.visit(&mut collector);
    collector.out
}

/// 表引用分段([schema,] name,含引号形态);表函数(带 args)不计。
/// 每段为 (原样文本, 是否加引号):PG 语义里仅未加引号的「引用侧」折叠小写。
pub fn table_refs(stmt: &Statement) -> Vec<Vec<(String, bool)>> {
    let mut out = Vec::new();
    let mut visit = |tf: &TableFactor| {
        if let TableFactor::Table { name, args, .. } = tf {
            if args.is_none() {
                out.push(
                    name.0
                        .iter()
                        .map(|p| match p {
                            sqlparser::ast::ObjectNamePart::Identifier(i) => {
                                (i.value.clone(), i.quote_style.is_some())
                            }
                            _ => (String::new(), false),
                        })
                        .collect(),
                );
            }
        }
    };
    let mut collector = TableFactorCollector { f: &mut visit };
    let _ = stmt.visit(&mut collector);
    out
}

struct TableFactorCollector<'a> {
    f: &'a mut dyn FnMut(&TableFactor),
}

impl Visitor for TableFactorCollector<'_> {
    type Break = ();

    fn pre_visit_table_factor(&mut self, tf: &TableFactor) -> std::ops::ControlFlow<()> {
        (self.f)(tf);
        std::ops::ControlFlow::Continue(())
    }
}

/// 语句内全部函数调用名(小写化;含 ctes/子查询/表函数参数/表函数本身)。
pub fn collect_func_names(stmt: &Statement) -> Vec<String> {
    struct FuncCollector {
        names: Vec<String>,
    }
    impl FuncCollector {
        fn push_object_name(&mut self, name: &sqlparser::ast::ObjectName) {
            if let Some(sqlparser::ast::ObjectNamePart::Identifier(id)) = name.0.last() {
                self.names.push(id.value.to_lowercase());
            }
        }
    }
    impl Visitor for FuncCollector {
        type Break = ();
        fn pre_visit_expr(&mut self, expr: &sqlparser::ast::Expr) -> std::ops::ControlFlow<()> {
            if let sqlparser::ast::Expr::Function(func) = expr {
                self.push_object_name(&func.name);
            }
            std::ops::ControlFlow::Continue(())
        }
        fn pre_visit_table_factor(&mut self, tf: &TableFactor) -> std::ops::ControlFlow<()> {
            // FROM 表函数(generate_series/pg_ls_dir 等)与内置 find_all(Func) 同语义
            if let TableFactor::Table {
                name,
                args: Some(_),
                ..
            } = tf
            {
                self.push_object_name(name);
            }
            std::ops::ControlFlow::Continue(())
        }
    }
    let mut c = FuncCollector { names: Vec::new() };
    let _ = stmt.visit(&mut c);
    c.names
}

/// AST 最大嵌套深度(解析期兜底:预扫描放行的括号外深链在此受控拒绝)。
pub fn ast_max_depth(stmt: &Statement) -> usize {
    struct DepthTracker {
        cur: usize,
        max: usize,
    }
    impl DepthTracker {
        fn enter(&mut self) {
            self.cur += 1;
            self.max = self.max.max(self.cur);
        }
        fn leave(&mut self) {
            self.cur = self.cur.saturating_sub(1);
        }
    }
    impl Visitor for DepthTracker {
        type Break = ();
        fn pre_visit_query(&mut self, _: &Query) -> std::ops::ControlFlow<()> {
            self.enter();
            std::ops::ControlFlow::Continue(())
        }
        fn post_visit_query(&mut self, _: &Query) -> std::ops::ControlFlow<()> {
            self.leave();
            std::ops::ControlFlow::Continue(())
        }
        fn pre_visit_select(&mut self, _: &Select) -> std::ops::ControlFlow<()> {
            self.enter();
            std::ops::ControlFlow::Continue(())
        }
        fn post_visit_select(&mut self, _: &Select) -> std::ops::ControlFlow<()> {
            self.leave();
            std::ops::ControlFlow::Continue(())
        }
        fn pre_visit_table_factor(&mut self, _: &TableFactor) -> std::ops::ControlFlow<()> {
            self.enter();
            std::ops::ControlFlow::Continue(())
        }
        fn post_visit_table_factor(&mut self, _: &TableFactor) -> std::ops::ControlFlow<()> {
            self.leave();
            std::ops::ControlFlow::Continue(())
        }
        fn pre_visit_expr(&mut self, _: &sqlparser::ast::Expr) -> std::ops::ControlFlow<()> {
            self.enter();
            std::ops::ControlFlow::Continue(())
        }
        fn post_visit_expr(&mut self, _: &sqlparser::ast::Expr) -> std::ops::ControlFlow<()> {
            self.leave();
            std::ops::ControlFlow::Continue(())
        }
    }
    let mut t = DepthTracker { cur: 0, max: 0 };
    let _ = stmt.visit(&mut t);
    t.max
}

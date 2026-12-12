//! 语句根分类与 AST 遍历工具。
//!
//! 词表对齐消费方内置路径的 sqlglot 类名(影子对拍以此为键):
//! 只读根 Select/Union/Subquery,其余一律拒绝;未收录语句形态按
//! sqlglot 的兜底语义归为 Command。
//!
//! 遍历纪律:内置路径的 `find`/`find_all` 是全树扫描,判定所需的
//! Query/Select 覆盖面必须是全树——结构下钻(根/CTE/集合链/派生表/
//! 嵌套 join)+ visitor 收集表达式层子查询(标量/EXISTS/IN/函数参数/
//! UNNEST/VALUES 等位置),漏掉任何出现位置都会让嵌套写/SELECT INTO/
//! CTE 遮蔽在该位置漏检(方向翻转向 fail-open)。visitor 钩子的引用
//! 生命周期短于语句借用,表达式子查询以自有克隆承载后再递归下钻。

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
        SetExpr::Query(inner) => match &*inner.body {
            // 括号包裹的数据修改((DELETE … RETURNING …) 是合法 PG 形态):
            // 只看最外层括号会误判成只读 Subquery 放行
            SetExpr::Insert(_) => RootKind::Blocked("Insert".into()),
            SetExpr::Update(_) => RootKind::Blocked("Update".into()),
            SetExpr::Delete(_) => RootKind::Blocked("Delete".into()),
            SetExpr::Values(_) => RootKind::Blocked("Values".into()),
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
        _ => RootKind::Blocked("Command".into()),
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

// ── 全树遍历(结构层,借用引用)──────────────────────────────

fn walk_body_tree<'b>(body: &'b SetExpr, visit: &mut impl FnMut(&'b Query)) {
    match body {
        SetExpr::Select(s) => {
            for twj in &s.from {
                walk_table_with_joins(twj, visit);
            }
            // selection/group/having/sort/limit 里的表达式子查询由克隆层收
        }
        SetExpr::Query(q) => walk_query_tree(q, visit),
        SetExpr::SetOperation { left, right, .. } => {
            walk_body_tree(left, visit);
            walk_body_tree(right, visit);
        }
        _ => {}
    }
}

fn walk_table_with_joins<'b>(
    twj: &'b sqlparser::ast::TableWithJoins,
    visit: &mut impl FnMut(&'b Query),
) {
    match &twj.relation {
        TableFactor::Derived { subquery, .. } => walk_query_tree(subquery, visit),
        TableFactor::NestedJoin {
            table_with_joins, ..
        } => {
            walk_table_with_joins(table_with_joins, visit);
        }
        _ => {}
    }
    for join in &twj.joins {
        match &join.relation {
            TableFactor::Derived { subquery, .. } => walk_query_tree(subquery, visit),
            TableFactor::NestedJoin {
                table_with_joins, ..
            } => {
                walk_table_with_joins(table_with_joins, visit);
            }
            _ => {}
        }
    }
}

fn walk_query_tree<'b>(q: &'b Query, visit: &mut impl FnMut(&'b Query)) {
    visit(q);
    if let Some(with) = &q.with {
        for cte in &with.cte_tables {
            walk_query_tree(&cte.query, visit);
        }
    }
    walk_body_tree(&q.body, visit);
}

// ── 全树遍历(表达式层,自有克隆)────────────────────────────

/// 表达式层子查询:visitor 全树收集后以自有克隆承载(hook 引用生命周期
/// 短于语句借用,自有克隆让后续递归下钻不受生命周期方差限制)。
#[derive(Default)]
struct ExprSubqueryClones {
    found: Vec<Query>,
}

impl Visitor for ExprSubqueryClones {
    type Break = ();

    fn pre_visit_expr(&mut self, expr: &sqlparser::ast::Expr) -> std::ops::ControlFlow<()> {
        if let sqlparser::ast::Expr::Subquery(q) = expr {
            self.found.push((**q).clone());
        }
        std::ops::ControlFlow::Continue(())
    }
}

/// 克隆出的子查询内部还可能含 CTE/派生表/更深层子查询/嵌套集合链,递归扫描。
fn scan_owned_queries(q: &Query, visit: &mut impl FnMut(&Query)) {
    visit(q);
    if let Some(with) = &q.with {
        for cte in &with.cte_tables {
            scan_owned_queries(&cte.query, visit);
        }
    }
    scan_owned_body(&q.body, visit);
    let mut sub = ExprSubqueryClones::default();
    let _ = q.visit(&mut sub);
    for inner in &sub.found {
        scan_owned_queries(inner, visit);
    }
}

fn scan_owned_body(body: &SetExpr, visit: &mut impl FnMut(&Query)) {
    match body {
        SetExpr::Select(s) => {
            let mut visit_derived = |subquery: &Query| scan_owned_queries(subquery, visit);
            for twj in &s.from {
                visit_derived_twj(twj, &mut visit_derived);
            }
        }
        SetExpr::Query(inner) => scan_owned_queries(inner, visit),
        SetExpr::SetOperation { left, right, .. } => {
            scan_owned_body(left, visit);
            scan_owned_body(right, visit);
        }
        _ => {}
    }
}

fn visit_derived_twj<'b>(
    twj: &'b sqlparser::ast::TableWithJoins,
    visit: &mut impl FnMut(&'b Query),
) {
    if let TableFactor::Derived { subquery, .. } = &twj.relation {
        visit(subquery);
    }
    if let TableFactor::NestedJoin {
        table_with_joins, ..
    } = &twj.relation
    {
        visit_derived_twj(table_with_joins, visit);
    }
    for join in &twj.joins {
        if let TableFactor::Derived { subquery, .. } = &join.relation {
            visit(subquery);
        }
        if let TableFactor::NestedJoin {
            table_with_joins, ..
        } = &join.relation
        {
            visit_derived_twj(table_with_joins, visit);
        }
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

fn dml_body_flag(body: &SetExpr) -> Option<&'static str> {
    match body {
        SetExpr::Insert(_) => Some("Insert"),
        SetExpr::Update(_) => Some("Update"),
        SetExpr::Delete(_) => Some("Delete"),
        _ => None,
    }
}

/// 语句内嵌套的写/DDL 节点(数据修改 CTE/派生表/LATERAL/表达式子查询等
/// 形态);返回内置词表节点名。
pub fn find_nested_write(stmt: &Statement) -> Option<&'static str> {
    if let Statement::Query(q) = stmt {
        let mut hit: Option<&'static str> = None;
        {
            let mut visit = |nested: &Query| {
                if hit.is_none() {
                    hit = dml_body_flag(&nested.body);
                }
            };
            walk_query_tree(q, &mut visit);
        }
        if hit.is_some() {
            return hit;
        }
    }
    let mut sub = ExprSubqueryClones::default();
    let _ = stmt.visit(&mut sub);
    let mut hit: Option<&'static str> = None;
    {
        let mut visit = |q: &Query| {
            if hit.is_none() {
                hit = dml_body_flag(&q.body);
            }
        };
        for q in &sub.found {
            scan_owned_queries(q, &mut visit);
        }
    }
    hit
}

/// 语句内全部 CTE 别名(小写折叠;含派生表/表达式子查询内的嵌套 CTE)。
pub fn collect_cte_names(stmt: &Statement) -> HashSet<String> {
    let mut out = HashSet::new();
    if let Statement::Query(q) = stmt {
        {
            let mut visit = |nested: &Query| {
                if let Some(with) = &nested.with {
                    for cte in &with.cte_tables {
                        out.insert(cte.alias.name.value.to_lowercase());
                    }
                }
            };
            walk_query_tree(q, &mut visit);
        }
    }
    let mut sub = ExprSubqueryClones::default();
    let _ = stmt.visit(&mut sub);
    {
        let mut visit = |q: &Query| {
            if let Some(with) = &q.with {
                for cte in &with.cte_tables {
                    out.insert(cte.alias.name.value.to_lowercase());
                }
            }
        };
        for q in &sub.found {
            scan_owned_queries(q, &mut visit);
        }
    }
    out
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

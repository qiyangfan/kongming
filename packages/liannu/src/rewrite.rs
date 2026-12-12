//! 行级改写:最外层 WHERE 注入(与消费方 datascope.rewrite 一比一移植)。
//!
//! 设计契约:
//! - 过滤谓词 AND 进最外层查询的 WHERE,列引用限定主表别名(JOIN 防歧义);
//! - UNION / FROM 为子查询等取不到主表的形态,原样返回不做改写;
//! - 谓词值一律命名绑定参数(km_ds_N),SQL 文本不含任何过滤值(防注入);
//! - 占位符渲 `:name` 风格(SQLAlchemy text 参数);
//! - 改写基于语句树副本(copy-on-apply),同一产物多次 apply 不叠加。

use sqlparser::ast::{
    BinaryOperator, Expr, Ident, InTarget, ObjectNamePart, SetExpr, Statement, TableAlias,
    TableFactor, Value, VisitMut, VisitorMut,
};

/// 过滤意图(与消费方 FilterType 同值集):SKIP/UNSUPPORTED 原样返回;
/// USER_EQ 等值;其余(DEPT_IN)IN 多值——else 归 IN 与内置实现一致。
const FILTER_SKIP: [&str; 2] = ["SKIP", "UNSUPPORTED"];
const FILTER_USER_EQ: &str = "USER_EQ";

/// 渲染前的方言对齐:内置产物中表别名一律显式 `AS` 形态,sqlparser 解析
/// 显式与否均按原文回显;这里统一置为显式,渲染即与内置逐字节同形。
struct AliasExplicitizer;

impl VisitorMut for AliasExplicitizer {
    type Break = ();

    fn pre_visit_table_factor(&mut self, tf: &mut TableFactor) -> std::ops::ControlFlow<()> {
        let alias: Option<&mut TableAlias> = match tf {
            TableFactor::Table { alias, .. } => alias.as_mut(),
            TableFactor::Derived { alias, .. } => alias.as_mut(),
            TableFactor::TableFunction { alias, .. } => alias.as_mut(),
            TableFactor::UNNEST { alias, .. } => alias.as_mut(),
            _ => None,
        };
        if let Some(a) = alias {
            a.explicit = true;
        }
        std::ops::ControlFlow::<()>::Continue(())
    }
}

/// 最外层 Select 的 FROM 为裸表时返回 (表名, 显式 schema 或 None, 别名或表名);
/// UNION/子查询 FROM 等取不到返 None。显式 schema 供调用方收窄列探测范围。
/// 表函数(FROM generate_series(..))为裸表形态:与内置 exp.Table 一致,名称为空。
pub fn main_table(statement: Option<&Statement>) -> Option<(String, Option<String>, String)> {
    let stmt = statement?;
    let Statement::Query(q) = stmt else {
        return None;
    };
    let SetExpr::Select(sel) = &*q.body else {
        return None;
    };
    let twj = sel.from.first()?;
    let TableFactor::Table {
        name, alias, args, ..
    } = &twj.relation
    else {
        return None;
    };
    if args.is_some() {
        // 表函数与内置 exp.Table(this=Func) 同形:table.name 为空 → ('', None)
        return Some((String::new(), None, String::new()));
    }
    let mut parts = name.0.iter().filter_map(|p| match p {
        ObjectNamePart::Identifier(i) => Some(i.value.clone()),
        _ => None,
    });
    let last = parts.next_back()?;
    // schema 段取倒数第二段(sqlglot Table.db 语义;三段式的 catalog 段不参与)
    let schema = parts.next_back().filter(|s| !s.is_empty());
    let qualifier = alias
        .as_ref()
        .map(|a| a.name.value.clone())
        .unwrap_or_else(|| last.clone());
    Some((last, schema, qualifier))
}

fn placeholder(n: usize) -> Expr {
    // Value::Placeholder 按存储字符串原样渲染,直接带冒号即得 :name 风格
    Expr::Value(Value::Placeholder(format!(":km_ds_{n}")).into())
}

/// 按意图改写:谓词 AND 进最外层 WHERE。SKIP 原样返回;Err 对应内置异常形态
/// (消费方按引擎异常降级,不得静默放行)。产物为改写后 SQL 文本。
/// 返回 (SQL, 实际绑定参数数):不可改写形态原样返回,参数数为 0。
pub fn apply_scope_filter(
    statement: Option<&Statement>,
    original_sql: &str,
    filter_type: &str,
    column: Option<&str>,
    value_count: usize,
) -> Result<(String, usize), String> {
    if FILTER_SKIP.contains(&filter_type) {
        return Ok((original_sql.to_string(), 0));
    }
    if filter_type != FILTER_USER_EQ && value_count == 0 {
        // 内置 exp.In(expressions=[]) 渲染 IN () 为非法 SQL;对齐为显式失败
        return Err("DEPT_IN requires at least one value".into());
    }
    if filter_type == FILTER_USER_EQ && value_count != 1 {
        // 内置 placeholders[0] 越界异常形态,对齐为显式失败
        return Err("USER_EQ requires exactly one value".into());
    }
    let Some((table_name, _, qualifier)) = main_table(statement) else {
        return Ok((original_sql.to_string(), 0));
    };
    if table_name.is_empty() {
        // 表函数 FROM:内置改写形态退化(空限定名),引擎保守原样不改写
        return Ok((original_sql.to_string(), 0));
    }
    let Some(Statement::Query(q)) = statement else {
        return Ok((original_sql.to_string(), 0));
    };
    let SetExpr::Select(_) = &*q.body else {
        return Ok((original_sql.to_string(), 0));
    };

    // copy-on-apply:改写基于语句树副本,同一产物多次 apply 不叠加
    let mut clone = Statement::Query(q.clone());
    let _ = clone.visit(&mut AliasExplicitizer);

    let col_expr = Expr::CompoundIdentifier(vec![
        Ident::new(qualifier),
        Ident::new(column.unwrap_or("")),
    ]);
    let predicate = if filter_type == FILTER_USER_EQ {
        Expr::BinaryOp {
            left: Box::new(col_expr),
            op: BinaryOperator::Eq,
            right: Box::new(placeholder(0)),
        }
    } else {
        let items: Vec<Expr> = (0..value_count).map(placeholder).collect();
        Expr::In {
            expr: Box::new(col_expr),
            target: InTarget::List(items),
            negated: false,
            global: false,
        }
    };

    let Statement::Query(qm) = &mut clone else {
        return Ok((original_sql.to_string(), 0));
    };
    let SetExpr::Select(sel) = &mut *qm.body else {
        return Ok((original_sql.to_string(), 0));
    };
    sel.selection = Some(match sel.selection.take() {
        Some(existing) => Expr::BinaryOp {
            left: Box::new(existing),
            op: BinaryOperator::And,
            right: Box::new(predicate),
        },
        None => predicate,
    });
    Ok((clone.to_string(), value_count))
}

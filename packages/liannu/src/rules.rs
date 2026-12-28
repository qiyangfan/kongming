//! 防火墙三闸判定:只读根白名单 + SELECT INTO + 写/DDL 节点 + 危险函数;
//! schema 作用域白名单;保留表拒读(CTE 遮蔽 + 保留 schema)。
//!
//! reason 词表与消费方内置路径逐字一致,影子对拍以此为键。
//! 清单成员经 `RulesConsts` 注入,此处不持字面值。

use std::collections::HashSet;

use crate::model::{
    classify_root, collect_cte_names, collect_func_names, find_nested_write, find_select_into,
    table_refs, RulesConsts,
};

type Verdict = (bool, Option<String>);

fn block(reason: String) -> Verdict {
    (false, Some(reason))
}

/// 解析门前置:超限/语法错误直接出 verdict,不进规则层。
pub fn gate(artifact: &crate::artifact::ParsedArtifact) -> Option<Verdict> {
    if artifact.depth_exceeded {
        return Some((false, artifact.depth_reason.clone()));
    }
    if let Some(e) = &artifact.parse_error {
        return Some((false, Some(format!("PARSE_ERROR: {e}"))));
    }
    None
}

/// 防火墙判定:只读根白名单 + SELECT INTO + 写/DDL 节点 + 危险函数。
pub fn check_firewall(artifact: &crate::artifact::ParsedArtifact) -> Verdict {
    if let Some(v) = gate(artifact) {
        return v;
    }
    let stmts = artifact.statements.as_deref().unwrap_or(&[]);
    if stmts.is_empty() || artifact.has_empty_segment {
        return block("EMPTY_STATEMENT".into());
    }
    for st in stmts {
        let root = classify_root(st);
        if !root.readonly() {
            return block(format!("BLOCKED_ROOT: {}", root.name()));
        }
        // SELECT ... INTO 是建表写操作(PG 专有形态),Select 根节点也要拦
        if find_select_into(st) {
            return block("BLOCKED_INTO".into());
        }
        // 语句内禁止出现任何写/DDL 节点(数据修改 CTE 等嵌套形态也拦)
        if let Some(node) = find_nested_write(st) {
            return block(format!("BLOCKED_NODE: {node}"));
        }
        // 危险函数拒用(服务器文件/系统操作/资源滥用)
        for name in collect_func_names(st) {
            if artifact.consts.forbidden_funcs.contains(&name) {
                return block(format!("FORBIDDEN_FUNC: {name}"));
            }
        }
    }
    (true, None)
}

/// schema 作用域白名单:显式限定的表引用仅允许落在 allowed_schemas 内。
/// PG 语义:仅未加引号的「引用侧」折叠小写;白名单本身不折叠。
pub fn check_schema_scope(
    artifact: &crate::artifact::ParsedArtifact,
    allowed: &HashSet<String>,
) -> Verdict {
    if let Some(v) = gate(artifact) {
        return v;
    }
    let stmts = artifact.statements.as_deref().unwrap_or(&[]);
    for st in stmts {
        for parts in table_refs(st) {
            let (name, _quoted) = parts.last().cloned().unwrap_or_default();
            if name.is_empty() {
                continue; // 表函数等无名节点
            }
            if parts.len() >= 3 {
                // 三段式引用(catalog 非空):PG 不支持跨库,出现即异常形态
                return block(format!("CROSS_SCHEMA: {}", parts[0].0));
            }
            if parts.len() == 2 {
                let (schema, quoted) = &parts[0];
                // 加引号精确比对;未加引号折叠小写(白名单本身不折叠)
                let hit = if *quoted {
                    allowed.contains(schema)
                } else {
                    allowed.contains(&schema.to_lowercase())
                };
                if !hit {
                    return block(format!("CROSS_SCHEMA: {schema}"));
                }
            }
        }
    }
    (true, None)
}

/// 保留表拒读:任何表引用的末段名命中保留前缀/名即拒绝(不限定 schema 也拦)。
/// CTE 别名命中保留名同样拒(遮蔽形态绕过防护);非保留 CTE 名引用与表函数放行;
/// 保留 schema 按显式限定名的 schema 段拒。
pub fn check_reserved_tables(artifact: &crate::artifact::ParsedArtifact) -> Verdict {
    if let Some(v) = gate(artifact) {
        return v;
    }
    let consts = &artifact.consts;
    let stmts = artifact.statements.as_deref().unwrap_or(&[]);
    for st in stmts {
        let cte_names = collect_cte_names(st);
        for alias in &cte_names {
            if prefixes_hit(consts, alias) || consts.reserved_names.contains(alias) {
                return block(format!("RESERVED_TABLE: {alias}"));
            }
        }
        for parts in table_refs(st) {
            let (name, _quoted) = parts.last().cloned().unwrap_or_default();
            if name.is_empty() {
                continue; // 表函数等无名节点
            }
            let name_lower = name.to_lowercase();
            // 保留 schema:显式限定名不受 search_path 约束,按 schema 段拒;
            // 该检查必须先于 CTE 豁免,否则 WITH t AS (...) SELECT * FROM rag.t 可绕过。
            if parts.len() >= 2 {
                let (schema, _quoted) = &parts[parts.len() - 2];
                if consts
                    .reserved_schemas
                    .iter()
                    .any(|s| *s == schema.to_lowercase())
                {
                    return block(format!("RESERVED_TABLE: {schema}.{name}"));
                }
            }
            if cte_names.contains(&name_lower) {
                continue; // 非保留 CTE 名引用(保留别名已在上方拒掉)
            }
            if prefixes_hit(consts, &name_lower) || consts.reserved_names.contains(&name_lower) {
                return block(format!("RESERVED_TABLE: {name}"));
            }
        }
    }
    (true, None)
}

fn prefixes_hit(consts: &RulesConsts, name: &str) -> bool {
    consts
        .reserved_prefixes
        .iter()
        .any(|p| name.starts_with(p.as_str()))
}

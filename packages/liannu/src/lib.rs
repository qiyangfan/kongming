//! liannu 原生核心(PyO3 模块 liannu._native):解析/判定/改写的 Rust 实现。
//!
//! Python 门面(liannu 包)持有全部对外类型与常量唯一定义处;本模块只做
//! 纯计算,入口经 allow_threads 释放 GIL。清单常量由门面每次注入,
//! 此处不持字面值——「唯一定义处」契约不受移植影响。

mod artifact;
mod depth;
mod model;
mod rewrite;
mod rules;

use std::collections::HashSet;
use std::sync::Arc;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// 原生入口统一 panic 兜底:转常规 ValueError,消费方按引擎异常降级
/// (pyo3 默认把 panic 转成 BaseException 子类,会穿透消费方 except Exception 的降级)。
fn guarded<T>(f: impl FnOnce() -> T) -> Result<T, String> {
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(f)).map_err(|payload| {
        let msg = payload
            .downcast_ref::<&str>()
            .map(|s| (*s).to_string())
            .or_else(|| payload.downcast_ref::<String>().cloned())
            .unwrap_or_else(|| "non-string panic payload".to_string());
        format!("native panic: {msg}")
    })
}

use crate::artifact::ParsedArtifact;
use crate::model::RulesConsts;

/// 一次 SQL 解析的原生产物;校验方法只读,apply 为终态操作。
#[pyclass]
struct NativeArtifact {
    inner: ParsedArtifact,
}

#[pymethods]
impl NativeArtifact {
    #[getter]
    fn sql(&self) -> &str {
        &self.inner.sql
    }

    #[getter]
    fn dialect(&self) -> &str {
        &self.inner.dialect
    }

    #[getter]
    fn max_depth(&self) -> i64 {
        self.inner.max_depth
    }

    #[getter]
    fn depth_exceeded(&self) -> bool {
        self.inner.depth_exceeded
    }

    #[getter]
    fn depth_reason(&self) -> Option<&str> {
        self.inner.depth_reason.as_deref()
    }

    #[getter]
    fn parse_error(&self) -> Option<&str> {
        self.inner.parse_error.as_deref()
    }

    /// 语句数(空段不计;与内置消费方「过滤 None 后计数」一致)。
    fn statement_count(&self) -> usize {
        self.inner.statement_count()
    }

    /// 首语句根名(内置词表)。
    fn first_root_name(&self) -> Option<String> {
        self.inner.first_root_name()
    }

    /// 首语句是否只读根。
    fn first_root_readonly(&self) -> Option<bool> {
        self.inner.first_root_readonly()
    }

    /// validate 用根语句三元组:(语句数, 首根名, 首根只读)。
    fn validate_roots(&self) -> (usize, Option<String>, Option<bool>) {
        self.inner.validate_roots()
    }

    /// 防火墙判定,归一化 (passed, reason)。
    fn check_firewall(&self, py: Python<'_>) -> PyResult<(bool, Option<String>)> {
        py.detach(|| guarded(|| self.inner.check_firewall()))
            .map_err(PyValueError::new_err)
    }

    /// schema 白名单判定。
    fn check_schema_scope(
        &self,
        py: Python<'_>,
        allowed_schemas: HashSet<String>,
    ) -> PyResult<(bool, Option<String>)> {
        py.detach(|| guarded(|| self.inner.check_schema_scope(&allowed_schemas)))
            .map_err(PyValueError::new_err)
    }

    /// 保留表拒读判定。
    fn check_reserved_tables(&self, py: Python<'_>) -> PyResult<(bool, Option<String>)> {
        py.detach(|| guarded(|| self.inner.check_reserved_tables()))
            .map_err(PyValueError::new_err)
    }

    /// 最外层裸表引用 (表名, 显式 schema|None);取不到为 None。
    fn main_table_ref(&self) -> Option<(String, Option<String>)> {
        self.inner.main_table_ref()
    }

    /// 谓词 AND 进最外层 WHERE;产物 (SQL, 参数名列表)。解析门未过 → ValueError
    /// (门面转换为 GuardError,消费方按引擎异常降级)。
    fn apply_scope_filter(
        &self,
        py: Python<'_>,
        filter_type: &str,
        column: Option<&str>,
        value_count: usize,
    ) -> PyResult<(String, Vec<String>)> {
        py.detach(|| {
            self.inner
                .apply_scope_filter(filter_type, column, value_count)
        })
        .map_err(PyValueError::new_err)
    }
}

/// 单遍解析入口:深度预扫描 → sqlparser 一次解析 → AST 深度兜底。
/// 清单常量(保留前缀/保留名/保留 schema/危险函数)由门面注入。
#[allow(clippy::too_many_arguments)]
#[pyfunction]
#[pyo3(signature = (sql, dialect, max_depth, prefixes, names, schemas, forbidden))]
fn parse_artifact(
    py: Python<'_>,
    sql: &str,
    dialect: &str,
    max_depth: i64,
    prefixes: Vec<String>,
    names: Vec<String>,
    schemas: Vec<String>,
    forbidden: Vec<String>,
) -> PyResult<NativeArtifact> {
    let consts = Arc::new(RulesConsts {
        reserved_prefixes: prefixes,
        reserved_names: names,
        reserved_schemas: schemas,
        forbidden_funcs: forbidden,
    });
    py.detach(|| {
        guarded(|| NativeArtifact {
            inner: ParsedArtifact::parse(sql, dialect, max_depth, consts),
        })
    })
    .map_err(PyValueError::new_err)
}

/// 轻量词法扫描:圆括号最大嵌套深度(不计引号内/注释内括号)。
#[pyfunction]
fn max_paren_depth(py: Python<'_>, sql: &str) -> PyResult<usize> {
    py.detach(|| guarded(|| depth::max_paren_depth(sql)))
        .map_err(PyValueError::new_err)
}

/// liannu._native 模块定义;Python 包名经 maturin module-name 配置注入。
#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(parse_artifact, m)?)?;
    m.add_function(wrap_pyfunction!(max_paren_depth, m)?)?;
    m.add_class::<NativeArtifact>()?;
    Ok(())
}

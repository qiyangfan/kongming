"""SQL 安全引擎适配层。`KM_SQLGUARD_MODE` 支持 builtin、shadow、primary;
primary 引擎失败时回退内置校验并记录审计,shadow 只记录差异,不改变内置判定。"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import sqlglot
from sqlglot import Expr
from sqlglot.errors import SqlglotError

from kongming.sqlfw.liannu_policy import (
    firewall_policy_doc,
    reserved_policy_doc,
    schema_policy_doc,
)

if TYPE_CHECKING:
    from kongming.sqlfw.verdict import Verdict

log = logging.getLogger(__name__)

MODE_BUILTIN = "builtin"
MODE_SHADOW = "shadow"
MODE_PRIMARY = "primary"
_MODES = (MODE_BUILTIN, MODE_SHADOW, MODE_PRIMARY)

# 接入收口:默认权威=安全引擎;内置路径保留为引擎缺失/异常时的降级回退
DEFAULT_MODE = MODE_PRIMARY
_OBSERVATION_CAP = 100

_lock = threading.Lock()
_mode: str = DEFAULT_MODE
_engine_module: Any | None = None
_engine: _LiannuClient | None = None
_engine_loaded = False
_stats = {"shadow_total": 0, "mismatch_total": 0, "fallback_total": 0}
_observations: deque[dict[str, object]] = deque(maxlen=_OBSERVATION_CAP)


class _LiannuClient:
    """复用 Liannu 引擎，并把策略报告映射回 Kongming 防火墙接口。"""

    def __init__(self, module: Any) -> None:
        self.module = module
        self.engine = module.Engine("postgres")
        self.firewall_policy = module.Policy(firewall_policy_doc(), dialect="postgres")
        self.reserved_policy = module.Policy(reserved_policy_doc(), dialect="postgres")

    @property
    def version(self) -> str:
        return str(self.module.__version__)

    def self_check(self) -> tuple[bool, str]:
        """同时检查原生绑定和 Kongming 策略能否正常判定。"""
        if not self.module.self_check():
            return False, "binding self-check failed"
        verdict = self.check("SELECT 1")
        if not verdict.passed:
            return False, verdict.reason or "policy smoke check failed"
        return True, self.version

    def check(self, sql: str, policy: Any | None = None) -> Verdict:
        """按指定策略判定 SQL，并转换结构化报告。"""
        selected = self.firewall_policy if policy is None else policy
        report = self.engine.check(sql, selected)
        return _verdict_from_report(report)

    def check_schema_scope(self, sql: str, allowed_schemas: set[str]) -> Verdict:
        """用请求级允许 schema 策略检查 SQL。"""
        policy = self.module.Policy(schema_policy_doc(allowed_schemas), dialect="postgres")
        return self.check(sql, policy)

    def check_reserved_tables(self, sql: str) -> Verdict:
        """只判定 Kongming 保留表与保留 schema。"""
        return self.check(sql, self.reserved_policy)

    def guard(self, sql: str, filter_spec: str) -> dict[str, Any]:
        """用 2.0 guard 检查行级过滤能否安全应用。"""
        return cast("dict[str, Any]", self.engine.guard(sql, filter_spec, self.firewall_policy))


def configure(mode: str, engine: object | None = None) -> None:
    """设置管线模式(进程级;启动自检或测试调用)。非法值安全回落 builtin。"""
    global _mode, _engine, _engine_module, _engine_loaded
    if mode not in _MODES:
        log.warning("SQLGUARD 非法模式 %r,回落 builtin", mode)
        mode = MODE_BUILTIN
    with _lock:
        _mode = mode
        _engine = None
        _engine_module = engine
        _engine_loaded = engine is not None


# 测试别名(与语义等价;configure 为公开 API)
set_mode = configure


def effective_mode() -> str:
    return _mode


def snapshot_stats() -> dict[str, int]:
    with _lock:
        return dict(_stats)


def observations() -> list[dict[str, object]]:
    """影子不一致观测(结构完整:sql/check/builtin/engine),最新在后。"""
    with _lock:
        return list(_observations)


def _load_engine() -> Any:
    """惰性加载 Liannu 引擎并构造策略;缺失或初始化失败时由调用方降级。"""
    global _engine, _engine_module, _engine_loaded
    if _engine is not None:
        return _engine
    if _engine_loaded and _engine_module is None:
        return None
    try:
        if _engine_module is None:
            import liannu

            _engine_module = liannu
        _engine = _LiannuClient(_engine_module)
        _engine_loaded = True
        log.info("SQLGUARD 引擎已加载 version=%s", _engine.version)
    except Exception as e:  # noqa: BLE001
        _engine_module = None
        _engine_loaded = True
        log.warning("SQLGUARD 引擎不可用,管线以内置路径运行: %s", e)
        return None
    return _engine


def get_engine_client() -> Any | None:
    """返回惰性加载的连弩客户端，缺失时返回空值。"""
    return _load_engine()


def startup_self_check() -> bool:
    """启动自检:绑定 + Kongming 策略冒烟;失败告警降级 builtin,不阻断启动。"""
    if _mode == MODE_BUILTIN:
        # builtin 模式引擎不参与:不触发引擎加载(缺失也不该有告警噪音)
        log.info("SQLGUARD 管线以内置路径运行 mode=builtin")
        return True
    engine = _load_engine()
    if engine is None:
        log.warning("SQLGUARD 引擎缺失,启动自检降级 builtin(不阻断)")
        _downgrade("engine missing")
        return False
    ok, detail = cast("tuple[bool, str]", engine.self_check())
    if not ok:
        log.warning("SQLGUARD 引擎自检失败(%s),降级 builtin(不阻断)", detail)
        _downgrade(f"self-check failed: {detail}")
        return False
    log.warning(
        "SQLGUARD 管线 mode=%s,活跃引擎=liannu version=%s,启动自检通过",
        _mode,
        detail,
    )
    return True


def _downgrade(reason: str) -> None:
    global _mode
    with _lock:
        _mode = MODE_BUILTIN
        _stats["fallback_total"] += 1
    log.warning("ENGINE_FALLBACK reason=%s scope=mode_downgrade", reason)


def _record_fallback(sql: str, check_name: str, exc: Exception) -> None:
    with _lock:
        _stats["fallback_total"] += 1
    log.warning(
        "ENGINE_FALLBACK check=%s category=%s:%s sql=%r",
        check_name,
        type(exc).__name__,
        exc,
        sql[:200],
    )


def _record_shadow(sql: str, check_name: str, builtin: object, engine: object) -> None:
    with _lock:
        _stats["shadow_total"] += 1
        same = builtin == engine
        if not same:
            _stats["mismatch_total"] += 1
    if not same:
        obs = {
            "sql": sql,
            "check": check_name,
            "builtin": builtin,
            "engine": engine,
        }
        with _lock:
            _observations.append(obs)
        log.warning(
            "SQLGUARD 影子不一致 check=%s builtin=%r engine=%r sql=%r",
            check_name,
            builtin,
            engine,
            sql[:200],
        )


def _verdict_tuple(v: Verdict) -> dict[str, object]:
    return {"passed": v.passed, "reason": v.reason}


def _verdict_from_report(report: dict[str, Any]) -> Verdict:
    """把 Liannu 报告的三态映射为防火墙布尔判定。"""
    from kongming.sqlfw.verdict import Verdict

    passed = report.get("verdict") == "PASS"
    reason = report.get("reason") or report.get("code")
    if not passed and not reason:
        reason = "LIANNU_INVALID_REPORT"
    return Verdict(passed, None if passed else str(reason))


def parse_guarded(sql: str) -> Guarded:
    return Guarded(sql)


def check(sql: str) -> Verdict:
    """整段 SQL 走解析与判定(原 firewall.check 语义;消费方已迁至本模块)。"""
    return parse_guarded(sql).check()


def check_schema_scope(sql: str, allowed_schemas: set[str]) -> Verdict:
    """整段 SQL 判定并追加 schema 白名单闸(原 firewall.check_schema_scope 语义)。"""
    return parse_guarded(sql).check_schema_scope(allowed_schemas)


def check_reserved_tables(sql: str) -> Verdict:
    """整段 SQL 判定并追加保留表闸(原 firewall.check_reserved_tables 语义)。"""
    return parse_guarded(sql).check_reserved_tables()


@dataclass(frozen=True)
class _BuiltinParse:
    statements: list[Expr | None]
    parse_error: str | None


class Guarded:
    """单遍解析产物 + 模式化判定门(三闸 + 行级改写结构)。"""

    def __init__(self, sql: str) -> None:
        self.sql = sql
        self._builtin_cache: _BuiltinParse | None = None
        self._engine_failed = False

    # ── 单遍解析(惰性,各自最多一次)────────────────────────────

    def _builtin(self) -> _BuiltinParse:
        if self._builtin_cache is None:
            try:
                sts: list[Expr | None] = list(sqlglot.parse(self.sql, dialect="postgres"))
                self._builtin_cache = _BuiltinParse(sts, None)
            except SqlglotError as e:
                # ParseError/TokenError 同族语法类拒绝;RecursionError 忠实透传
                # (内置路径行为契约与切换前逐字一致,含深嵌套栈溢出形态)
                self._builtin_cache = _BuiltinParse([], str(e))
        return self._builtin_cache

    def _engine_ok(self) -> Any:
        """返回可用引擎;请求期间发生异常后改走内置实现。"""
        if self._engine_failed:
            return None
        return _load_engine()

    # ── 判定门(模式化)────────────────────────────────────────

    def check(self) -> Verdict:
        return self._resolve("check", self._builtin_check, self._engine_check)

    def check_schema_scope(self, allowed_schemas: set[str]) -> Verdict:
        return self._resolve(
            "check_schema_scope",
            lambda: self._builtin_scope(allowed_schemas),
            lambda engine: engine.check_schema_scope(self.sql, allowed_schemas),
        )

    def check_reserved_tables(self) -> Verdict:
        return self._resolve(
            "check_reserved_tables",
            self._builtin_reserved,
            self._engine_reserved,
        )

    def _engine_check(self, engine: _LiannuClient) -> Verdict:
        """执行只读防火墙与危险函数判定。"""
        return engine.check(self.sql)

    def _engine_reserved(self, engine: _LiannuClient) -> Verdict:
        """判定保留对象，并补上引擎尚未覆盖的 CTE 别名。"""
        return self._preserve_reserved_aliases(engine.check_reserved_tables(self.sql))

    def _preserve_reserved_aliases(self, verdict: Verdict) -> Verdict:
        """切主时继续拒绝被声明为 Kongming 保留名的 CTE 别名。"""
        # TODO: 引擎判过保留对象后,此处补跑内置保留表检查兜 CTE 别名覆盖;
        # 待引擎覆盖 CTE 别名判定后删除本兜底。
        if _mode == MODE_PRIMARY and verdict.passed:
            compatibility = self._builtin_reserved()
            if not compatibility.passed:
                return compatibility
        return verdict

    def _resolve(
        self,
        check_name: str,
        builtin_fn: Callable[[], Verdict],
        engine_fn: Callable[[Any], Verdict],
    ) -> Verdict:
        if _mode == MODE_BUILTIN:
            return builtin_fn()
        engine = self._engine_ok()
        if engine is None:
            return builtin_fn()
        try:
            engine_verdict: Verdict = engine_fn(engine)
        except Exception as e:  # noqa: BLE001
            self._engine_failed = True
            _record_fallback(self.sql, check_name, e)
            return builtin_fn()
        if _mode == MODE_PRIMARY:
            return engine_verdict
        # shadow:内置权威,引擎只观测
        builtin_verdict: Verdict = builtin_fn()
        _record_shadow(
            self.sql, check_name, _verdict_tuple(builtin_verdict), _verdict_tuple(engine_verdict)
        )
        return builtin_verdict

    # ── 内置路径判定(共享单次解析;规则体在 firewall 一比一保留)──────

    def _builtin_check(self) -> Verdict:
        from kongming.sqlfw import firewall
        from kongming.sqlfw.verdict import Verdict

        bp = self._builtin()
        if bp.parse_error is not None:
            return Verdict(False, f"PARSE_ERROR: {bp.parse_error}")
        return firewall.check_statements(bp.statements)

    def _builtin_scope(self, allowed: set[str]) -> Verdict:
        from kongming.sqlfw import firewall
        from kongming.sqlfw.verdict import Verdict

        bp = self._builtin()
        if bp.parse_error is not None:
            return Verdict(False, f"PARSE_ERROR: {bp.parse_error}")
        return firewall.check_schema_scope_statements(bp.statements, allowed)

    def _builtin_reserved(self) -> Verdict:
        from kongming.sqlfw import firewall
        from kongming.sqlfw.verdict import Verdict

        bp = self._builtin()
        if bp.parse_error is not None:
            return Verdict(False, f"PARSE_ERROR: {bp.parse_error}")
        return firewall.check_reserved_tables_statements(bp.statements)

    # ── 行级改写结构(datascope 复用同一产物)─────────────────────

    def main_table_ref(self) -> tuple[str, str | None] | None:
        from kongming.datascope import rewrite

        bp = self._builtin()
        if bp.parse_error is not None:
            return None
        return rewrite.extract_main_table_statement(bp.statements[0] if bp.statements else None)

    def apply_filter(
        self, filter_type: str, column: str | None, values: Sequence[object]
    ) -> tuple[str, dict[str, object]]:
        from kongming.datascope import rewrite

        if _mode == MODE_PRIMARY:
            engine = self._engine_ok()
            filter_spec = _filter_spec(filter_type, column, len(values))
            if engine is not None and filter_spec is not None:
                try:
                    result = engine.guard(self.sql, filter_spec)
                    _validate_guard_result(result, len(values))
                except Exception as e:
                    report_value: object = getattr(e, "report", None)
                    if isinstance(report_value, dict):
                        report = cast(dict[str, object], report_value)
                        if report.get("verdict") in {"BLOCKED", "ERROR"}:
                            raise ValueError(_report_message(report)) from e
                    if isinstance(e, ValueError):
                        raise
                    self._engine_failed = True
                    _record_fallback(self.sql, "apply_filter", e)
        bp = self._builtin()
        if bp.parse_error is not None:
            raise ValueError(f"PARSE_ERROR: {bp.parse_error}")
        return rewrite.apply_filter_statement(
            bp.statements[0] if bp.statements else None,
            self.sql,
            filter_type=filter_type,
            column=column,
            values=values,
        )


def _filter_spec(filter_type: str, column: str | None, value_count: int) -> str | None:
    """把 Kongming 范围类型映射为引擎 guard 过滤语法。"""
    if filter_type == "USER_EQ":
        return f"{column}:eq" if column else None
    if filter_type == "DEPT_IN":
        return f"{column}:in:{value_count}" if column else None
    return None


def _report_message(report: dict[str, Any]) -> str:
    """生成包含问题码的稳定拒绝原因。"""
    code = report.get("code")
    reason = report.get("reason")
    if code and reason and str(reason).startswith(str(code)):
        return str(reason)
    if code and reason:
        return f"{code}: {reason}"
    if code:
        return str(code)
    return str(reason or "Liannu blocked guarded SQL")


def _validate_guard_result(result: dict[str, Any], value_count: int) -> None:
    """确认 Liannu 返回可执行计划(plan/1)且过滤参数数量与范围值一致。"""
    if result.get("verdict") in {"BLOCKED", "ERROR"}:
        raise ValueError(_report_message(result))
    if result.get("plan_version") != "plan/1":
        raise RuntimeError("Liannu guard returned an invalid execution plan")
    expected_names = [f"ds_{index}" for index in range(value_count)]
    if result.get("params") != expected_names:
        raise RuntimeError("Liannu guard returned unexpected parameter names")

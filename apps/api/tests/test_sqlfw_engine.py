"""SQL 安全引擎接入测试:影子对拍/降级 fallback/深嵌套受控/单遍复用。"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Generator
from typing import cast

import pytest
import sqlglot

from kongming.sqlfw import firewall, guard

GOOD = "SELECT * FROM customer"
BAD = "DELETE FROM customer WHERE id = 1"
DEEP = "SELECT *" + " FROM (" * 40 + "t" + ")" * 40  # 括号深度 40 > 引擎默认上限 32


class _FakeVerdict:
    def __init__(self, passed: bool, reason: str | None = None) -> None:
        self.passed = passed
        self.reason = reason


class _FakeEngine:
    """按 Liannu 模块与报告接口工作的假引擎。"""

    __version__ = "3.0.0-fake"

    def __init__(
        self,
        *,
        verdicts: dict[str, _FakeVerdict] | None = None,
        boom: bool = False,
        self_check_ok: bool = True,
    ) -> None:
        self._verdicts = verdicts
        self._boom = boom
        self._self_check_ok = self_check_ok
        self.checked: list[tuple[str, dict[str, object]]] = []

    def Engine(self, dialect: str) -> _FakeEngine:
        assert dialect == "postgres"
        return self

    def Policy(self, doc: dict[str, object], *, dialect: str) -> dict[str, object]:
        assert dialect == "postgres"
        return doc

    def self_check(self) -> bool:
        return self._self_check_ok

    def check(self, sql: str, policy: dict[str, object]) -> dict[str, object]:
        if self._boom:
            raise RuntimeError("engine boom")
        self.checked.append((sql, policy))
        if "allowed_schemas" in policy:
            key = "scope"
        elif "reserved_table_names" in policy and "forbidden_functions" not in policy:
            key = "reserved"
        else:
            key = "check"
        verdict = (self._verdicts or {}).get(key, _FakeVerdict(True))
        return {
            "verdict": "PASS" if verdict.passed else "BLOCKED",
            "reason": verdict.reason or "",
        }

    def guard(self, sql: str, filter_spec: str, policy: dict[str, object]) -> dict[str, object]:
        if self._boom:
            raise RuntimeError("engine boom")
        count = int(filter_spec.rsplit(":", 1)[-1]) if ":in:" in filter_spec else 1
        return {"plan_version": "plan/1", "sql": sql, "params": [f"ds_{i}" for i in range(count)]}


@pytest.fixture(autouse=True)
def _reset_guard() -> Generator[None]:  # pyright: ignore[reportUnusedFunction]
    # 会话级 alembic upgrade 的 fileConfig(disable_existing_loggers)会把
    # 收集期已创建的模块 logger 置 disabled;本模块断言审计日志,先复启。
    logging.getLogger("kongming.sqlfw.guard").disabled = False
    guard.configure("builtin")
    yield  # type: ignore[misc]
    guard.configure("builtin")


# ============ 影子模式:内置权威,引擎只观测 ============


def test_shadow_builtin_authoritative_on_mismatch() -> None:
    """引擎误判 BAD 为 PASS:影子模式不得改变判定,不一致须完整记录。"""
    guard.configure("shadow", engine=_FakeEngine(verdicts={"check": _FakeVerdict(True)}))
    v = firewall.check(BAD)
    assert not v.passed, "影子模式引擎误判不得生效"
    assert v.reason is not None and v.reason.startswith("BLOCKED_ROOT")

    obs = [o for o in guard.observations() if o["check"] == "check"]
    assert obs, "不一致必须留痕"
    latest = obs[-1]
    builtin = cast("dict[str, object]", latest["builtin"])
    engine_v = cast("dict[str, object]", latest["engine"])
    # 记录结构完整:SQL + 检查名 + 双方判定
    assert latest["sql"] == BAD
    assert builtin["passed"] is False
    assert str(builtin["reason"]).startswith("BLOCKED_ROOT")
    assert engine_v["passed"] is True
    stats = guard.snapshot_stats()
    assert stats["shadow_total"] >= 1
    assert stats["mismatch_total"] >= 1


def test_lazy_engine_persists_after_startup_self_check() -> None:
    """真实时序回归:startup 自检消费一次惰性加载后,运行时对拍仍走引擎。

    回归缺陷:_load_engine 成功后只置 _engine_loaded 不存 _engine,
    后续调用返 None,shadow 对拍静默降级 builtin。
    """
    guard.configure("shadow")
    assert guard.startup_self_check()
    assert guard.effective_mode() == "shadow"
    # stats 为进程级累计计数,断言用增量
    before = guard.snapshot_stats()
    assert firewall.check(GOOD).passed
    stats = guard.snapshot_stats()
    assert stats["shadow_total"] >= before["shadow_total"] + 1, (
        "启动自检后影子对拍应仍计数(惰性加载须持久)"
    )
    assert stats["mismatch_total"] == before["mismatch_total"]
    assert stats["fallback_total"] == before["fallback_total"]


def test_shadow_engine_block_does_not_affect_pass() -> None:
    """引擎误拦 GOOD:影子模式判定不受影响。"""
    guard.configure("shadow", engine=_FakeEngine(verdicts={"check": _FakeVerdict(False, "X")}))
    assert firewall.check(GOOD).passed


def test_shadow_zero_mismatch_when_agree() -> None:
    """引擎未注入(builtin 路径即真实实现)时影子无不一致;计数口径不漂。"""
    guard.configure("shadow", engine=None)  # 引擎不可用:影子退化为纯内置,不告警不计数
    before = guard.snapshot_stats()
    assert firewall.check(GOOD).passed
    # 计数器为进程级累计,断言用增量
    assert guard.snapshot_stats()["fallback_total"] == before["fallback_total"]


# ============ 切主模式:引擎权威 + 请求级降级============


def test_primary_engine_verdict_authoritative() -> None:
    guard.configure("primary", engine=_FakeEngine(verdicts={"check": _FakeVerdict(False, "ENG")}))
    before = guard.snapshot_stats()
    v = firewall.check(GOOD)
    assert not v.passed and v.reason == "ENG"
    # 计数器为进程级累计,断言用增量
    assert guard.snapshot_stats()["fallback_total"] == before["fallback_total"]


def test_primary_engine_exception_request_level_fallback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """引擎运行期异常:请求级回落内置,判定语义不变,ENGINE_FALLBACK 留痕计数。"""
    guard.configure("primary", engine=_FakeEngine(boom=True))
    with caplog.at_level(logging.WARNING, logger="kongming.sqlfw.guard"):
        v = firewall.check(GOOD)
    assert v.passed, "降级后判定应与内置路径一致(不失败)"
    stats = guard.snapshot_stats()
    assert stats["fallback_total"] >= 1
    assert any("ENGINE_FALLBACK" in r.getMessage() for r in caplog.records)


def test_primary_engine_parse_boom_falls_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """引擎解析期抛异常:同样请求级降级,BAD 由内置兜底拦截而非异常逃逸成 500。"""

    class _ParseBoom(_FakeEngine):
        def check(self, sql: str, policy: dict[str, object]) -> dict[str, object]:
            raise RuntimeError("parse boom")

    guard.configure("primary", engine=_ParseBoom())
    with caplog.at_level(logging.WARNING, logger="kongming.sqlfw.guard"):
        v = firewall.check(BAD)
    assert not v.passed
    assert v.reason is not None and v.reason.startswith("BLOCKED_ROOT")
    assert guard.snapshot_stats()["fallback_total"] >= 1
    assert any("ENGINE_FALLBACK" in r.getMessage() for r in caplog.records)


# ============ plan/1 计划契约(3.0.0 序列化形态)============


class _FacadeBugError(Exception):
    """模拟 liannu 3.0.0 Python 门面缺陷:成功计划经异常 report 属性携带。"""

    def __init__(self, report: dict[str, object]) -> None:
        self.report = report
        super().__init__("None: ")


def test_validate_guard_result_accepts_plan1() -> None:
    """plan/1 形态(无 status 字段)必须被接受;拒绝报告与畸形形态各有其径。"""
    from kongming.sqlfw import guard as guard_module

    validate = guard_module._validate_guard_result  # pyright: ignore[reportPrivateUsage]
    validate({"plan_version": "plan/1", "params": ["ds_0", "ds_1"]}, 2)
    with pytest.raises(ValueError):
        validate({"verdict": "BLOCKED", "code": "SCOPE_NOT_APPLIED", "reason": "no main table"}, 1)
    with pytest.raises(RuntimeError):
        validate({"params": ["ds_0"]}, 1)


def test_apply_filter_primary_survives_facade_bug() -> None:
    """3.0.0 门面缺陷(成功计划走异常携带):不得误判为拒绝或降级。

    liannu 3.0.0 门面在 guard 成功路径误抛异常、计划挂在 .report 上
    (修复见 liannu CHANGELOG 未发布节)。闸层须识别计划形态即通过,
    产物照常由内置改写生成,且不落粘性降级。
    """
    from kongming.datascope import rewrite
    from kongming.datascope.models import FilterType, ScopeFilter

    plan: dict[str, object] = {"plan_version": "plan/1", "sql": "ignored", "params": ["ds_0"]}

    class _FacadeBug(_FakeEngine):
        def guard(self, sql: str, filter_spec: str, policy: dict[str, object]) -> dict[str, object]:
            raise _FacadeBugError(plan)

    sql = "SELECT c.name FROM customer c WHERE c.id > 1"
    flt = ScopeFilter(type=FilterType.USER_EQ, column="create_by", values=["u-1"])
    expected_sql, expected_params = rewrite.apply_filter(sql, flt)

    guard.configure("primary", engine=_FacadeBug())
    before = guard.snapshot_stats()
    g = guard.parse_guarded(sql)
    sql_out, params = g.apply_filter(flt.type.value, flt.column, flt.values)
    assert sql_out == expected_sql
    assert params == expected_params
    assert guard.snapshot_stats()["fallback_total"] == before["fallback_total"]


def test_real_engine_guard_plan_contract() -> None:
    """真引擎冒烟:guard 产物必为 plan/1;Fake 测不到序列化漂移,本用例兜底。

    门面两种形态均接受:修复版直接返回计划;3.0.0 缺陷版经 BlockedError.report
    携带。apps/api 的 liannu 是硬依赖,真 wheel 必在环境内。
    """
    guard.configure("primary")
    client = guard._load_engine()  # pyright: ignore[reportPrivateUsage]
    assert client is not None, "liannu 硬依赖缺失:环境装配错误"
    raw: object
    try:
        raw = client.engine.guard(
            "SELECT * FROM customer WHERE id = 1", "create_by:eq", client.firewall_policy
        )
    except Exception as e:  # noqa: BLE001
        raw = getattr(e, "report", None)
    assert isinstance(raw, dict)
    plan: dict[str, object] = cast("dict[str, object]", raw)
    assert plan.get("plan_version") == "plan/1"
    assert plan.get("params") == ["ds_0"]


def test_real_engine_guard_rejections() -> None:
    """真引擎拒绝路径:BLOCKED 与 PARSE_ERROR 均以异常呈现且报告 verdict 可读。

    拒绝路径在门面修复前后形态一致(一律异常携带报告),不受升 3.0.1 影响。
    """
    guard.configure("primary")
    client = guard._load_engine()  # pyright: ignore[reportPrivateUsage]
    assert client is not None, "liannu 硬依赖缺失:环境装配错误"
    for sql, expected_verdict in (("DELETE FROM customer", "BLOCKED"), ("SELEC 1", "ERROR")):
        raw: object
        try:
            raw = client.engine.guard(sql, "create_by:eq", client.firewall_policy)
        except Exception as e:  # noqa: BLE001
            raw = getattr(e, "report", None)
        assert isinstance(raw, dict), sql
        report: dict[str, object] = cast("dict[str, object]", raw)
        assert report.get("verdict") == expected_verdict, sql


# ============ 深嵌套受控(引擎模式)============


def test_deep_nested_controlled_error_in_primary() -> None:
    """超限深嵌套:受控 DEPTH_EXCEEDED 拒绝,而非 RecursionError 栈溢出。"""
    guard.configure("primary", engine=None)  # 真实引擎(liannu 已安装时)
    v = firewall.check(DEEP)
    assert not v.passed
    assert v.reason is not None and v.reason.startswith("DEPTH_EXCEEDED")


# ============ 单遍解析复用============


def test_single_parse_shared_in_builtin(monkeypatch: pytest.MonkeyPatch) -> None:
    """内置路径:同一 SQL 的三闸 + 改写结构共享一次解析(解析计数探针)。"""
    count = {"n": 0}
    real_parse = sqlglot.parse

    def counting_parse(sql: str, *a: object, **kw: object) -> object:
        count["n"] += 1
        return real_parse(sql, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(sqlglot, "parse", counting_parse)
    guard.configure("builtin")
    g = guard.parse_guarded("SELECT * FROM customer")
    g.check()
    g.check_reserved_tables()
    g.check_schema_scope({"public"})
    g.main_table_ref()
    g.apply_filter("USER_EQ", "create_by", ["u-1"])
    assert count["n"] == 1, f"五次消费应共享一次解析,实际 parse {count['n']} 次"


def test_engine_mode_matches_builtin_rewrite_byte_equal() -> None:
    """主模式改写产物与内置路径逐字节一致。"""
    from kongming.datascope import rewrite
    from kongming.datascope.models import FilterType, ScopeFilter

    flt = ScopeFilter(type=FilterType.USER_EQ, column="create_by", values=["u-1"])
    sql = "SELECT c.name FROM customer c WHERE c.id > 1"
    builtin_sql, builtin_params = rewrite.apply_filter(sql, flt)

    guard.configure("primary", engine=None)
    g = guard.parse_guarded(sql)
    engine_sql, engine_params = g.apply_filter(flt.type.value, flt.column, flt.values)
    assert engine_sql == builtin_sql
    assert engine_params == builtin_params


# ============ 模式解析与启动自检============


def test_default_mode_is_primary() -> None:
    """接入收口:默认判定权威为安全引擎,内置路径降为降级回退(防回漂钉)。"""
    assert guard.DEFAULT_MODE == "primary"
    from kongming.config import Settings

    assert Settings.model_fields["sqlguard_mode"].default == "primary"


def test_invalid_mode_falls_back_to_builtin(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="kongming.sqlfw.guard"):
        guard.configure("bogus")
    assert guard.effective_mode() == "builtin"
    assert any("SQLGUARD" in r.getMessage() for r in caplog.records)


def test_self_check_failure_downgrades(caplog: pytest.LogCaptureFixture) -> None:
    """引擎自检失败:告警降级内置,不阻断启动。"""

    class _SickEngine(_FakeEngine):
        def __init__(self) -> None:
            super().__init__(self_check_ok=False)

    guard.configure("primary", engine=_SickEngine())
    with caplog.at_level(logging.WARNING, logger="kongming.sqlfw.guard"):
        ok = guard.startup_self_check()
    assert not ok
    assert guard.effective_mode() == "builtin"
    assert any("SQLGUARD" in r.getMessage() for r in caplog.records)


def test_guarded_identity_isolated() -> None:
    """不同 SQL 的 Guarded 互不串产物;params 键稳定。"""
    guard.configure("builtin")
    g = guard.parse_guarded(GOOD)
    sql, params = g.apply_filter("USER_EQ", "create_by", [str(uuid.uuid4())])
    assert "create_by = :km_ds_0" in sql
    assert set(params) == {"km_ds_0"}

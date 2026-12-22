"""验证 agent validate 引擎的纯解析行为。

引擎贡献单遍解析,validate 判定逻辑(MULTI_STATEMENT/只读根)本地派生;
影子:内置权威,引擎只对拍;切主:引擎权威,异常请求级降级;深嵌套受控。
"""

import logging
from collections.abc import Generator
from typing import Any

import pytest
import sqlglot
from sqlglot import exp

from kongming_agent import sqlguard
from kongming_agent.graph.state import ValidationResult

GOOD = "SELECT * FROM customer"
BAD_ROOT = "DELETE FROM customer"
DEEP = "SELECT *" + " FROM (" * 40 + "t" + ")" * 40


@pytest.fixture(autouse=True)
def _reset() -> Generator[None]:  # pyright: ignore[reportUnusedFunction]
    logging.getLogger("kongming_agent.sqlguard").disabled = False
    sqlguard.configure("builtin")
    yield  # type: ignore[misc]
    sqlguard.configure("builtin")


class _FakeEngine:
    """假 Liannu 2.0 模块:按 SQL 返回报告或模拟检查失败。"""

    __version__ = "2.0.0-fake"

    def __init__(
        self,
        *,
        verdict_sql: str | None = None,
        verdict: str = "BLOCKED",
        boom: bool = False,
        self_check_ok: bool = True,
    ) -> None:
        self._verdict_sql = verdict_sql
        self._verdict = verdict
        self._boom = boom
        self._self_check_ok = self_check_ok

    def Engine(self, dialect: str) -> Any:
        assert dialect == "postgres"
        return self

    def Policy(self, doc: dict[str, Any], *, dialect: str) -> dict[str, Any]:
        assert dialect == "postgres"
        return doc

    def check(self, sql: str, policy: dict[str, Any]) -> dict[str, Any]:
        if self._boom:
            raise RuntimeError("engine boom")
        target = self._verdict_sql if self._verdict_sql is not None else sql
        statements = [
            statement for statement in sqlglot.parse(target, dialect="postgres") if statement
        ]
        is_readonly = bool(statements) and all(
            isinstance(statement, (exp.Select, exp.Union, exp.Subquery)) for statement in statements
        )
        verdict = "PASS" if is_readonly else self._verdict
        return {
            "verdict": verdict,
            "code": "" if verdict == "PASS" else "BLOCKED_ROOT",
            "reason": "" if verdict == "PASS" else "BLOCKED_ROOT: Delete",
            "statement_count": len(statements),
            "findings": [],
        }

    def self_check(self) -> bool:
        return self._self_check_ok


def test_shadow_builtin_authoritative_on_mismatch() -> None:
    """引擎误判(把 GOOD 解析成 DELETE):影子模式判定不受影响,不一致计数。"""
    sqlguard.configure("shadow", engine=_FakeEngine(verdict_sql=BAD_ROOT))
    before = sqlguard.snapshot_stats()
    r = sqlguard.validate(GOOD)
    assert r.passed
    stats = sqlguard.snapshot_stats()
    assert stats["mismatch_total"] == before["mismatch_total"] + 1
    assert stats["shadow_total"] == before["shadow_total"] + 1


def test_lazy_engine_persists_after_startup_self_check() -> None:
    """真实时序回归:startup 自检消费一次惰性加载后,运行时对拍仍走引擎。

    回归缺陷:_load_engine 成功后只置 _engine_loaded 不存 _engine,
    后续调用返 None,shadow 对拍静默降级 builtin。
    """
    assert sqlguard.startup_self_check("shadow")
    assert sqlguard.effective_mode() == "shadow"
    # stats 为进程级累计计数,断言用增量
    before = sqlguard.snapshot_stats()
    r = sqlguard.validate(GOOD)
    stats = sqlguard.snapshot_stats()
    assert stats["shadow_total"] >= before["shadow_total"] + 1, (
        "启动自检后影子对拍应仍计数(惰性加载须持久)"
    )
    assert stats["mismatch_total"] == before["mismatch_total"]
    assert stats["fallback_total"] == before["fallback_total"]
    assert r.passed


def test_primary_engine_parse_authoritative() -> None:
    """切主:引擎解析产物权威(本例引擎把 GOOD 判成写根 → 拦截)。"""
    sqlguard.configure("primary", engine=_FakeEngine(verdict_sql=BAD_ROOT))
    before = sqlguard.snapshot_stats()
    r = sqlguard.validate(GOOD)
    assert not r.passed
    assert r.reason == "BLOCKED_ROOT: Delete"
    assert r.permission_block
    assert sqlguard.snapshot_stats()["fallback_total"] == before["fallback_total"]


def test_primary_engine_boom_falls_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """引擎运行期异常:请求级降级内置,ENGINE_FALLBACK 留痕,判定不失败。"""
    sqlguard.configure("primary", engine=_FakeEngine(boom=True))
    with caplog.at_level(logging.WARNING, logger="kongming_agent.sqlguard"):
        r = sqlguard.validate(GOOD)
    assert isinstance(r, ValidationResult) and r.passed
    assert sqlguard.snapshot_stats()["fallback_total"] >= 1
    assert any("ENGINE_FALLBACK" in rec.getMessage() for rec in caplog.records)


def test_deep_nested_controlled_in_primary() -> None:
    """深嵌套受控:DEPTH_EXCEEDED 拒绝,不再 RecursionError;非权限类(可重试)。"""
    sqlguard.configure("primary", engine=None)  # 真实引擎
    r = sqlguard.validate(DEEP)
    assert not r.passed
    assert r.reason.startswith("DEPTH_EXCEEDED")
    assert not r.permission_block


def test_invalid_mode_falls_to_builtin() -> None:
    sqlguard.configure("bogus")
    assert sqlguard.effective_mode() == "builtin"
    assert sqlguard.validate(BAD_ROOT).permission_block


def test_self_check_failure_downgrades(caplog: pytest.LogCaptureFixture) -> None:
    class _Sick(_FakeEngine):
        def self_check(self) -> bool:
            return False

    with caplog.at_level(logging.WARNING, logger="kongming_agent.sqlguard"):
        ok = sqlguard.startup_self_check("primary", engine=_Sick())
    assert not ok
    assert sqlguard.effective_mode() == "builtin"
    assert any("SQLGUARD" in rec.getMessage() for rec in caplog.records)


@pytest.mark.parametrize(
    ("sql", "kind"),
    [
        ("SELECT COUNT(*) FROM t", "count"),
        ("SELECT COUNT(DISTINCT user_id) FROM t", "count"),
        ("SELECT SUM(amount)::numeric FROM t", "sum"),
        ("SELECT ROUND(SUM(amount), 2) FROM t", "sum"),
        ("SELECT COALESCE(AVG(x), 0) FROM t", "avg"),
        ("SELECT MAX(x) FROM t", "max"),
        ("SELECT MIN(x) FROM t", "min"),
        ("SELECT COUNT(*) FILTER (WHERE status = 'paid') FROM t", "count"),
        ("SELECT SUM(amount) FILTER (WHERE status = 'paid') FROM t", "sum"),
        ("SELECT x FROM t", None),
        ("SELECT SUM(x) + 1 FROM t", None),
        ("SELECT SUM(x) / COUNT(*) FROM t", None),
        ("SELECT CASE WHEN x > 0 THEN SUM(x) ELSE 0 END FROM t", None),
        ("SELECT COUNT(*), SUM(x) FROM t", None),
        ("", None),
        ("not sql", None),
    ],
)
def test_scalar_aggregate_kind_from_sql_shape(sql: str, kind: str | None) -> None:
    """标量措辞只认 SQL 聚合结构;算术/多聚合/非查询一律 None。"""
    assert sqlguard.scalar_aggregate_kind(sql) == kind


def test_default_mode_is_primary() -> None:
    """接入收口:默认判定权威为安全引擎,内置路径降为降级回退(防回漂钉)。"""
    assert sqlguard.DEFAULT_MODE == "primary"
    from kongming_agent.settings import Settings

    assert Settings.model_fields["sqlguard_mode"].default == "primary"

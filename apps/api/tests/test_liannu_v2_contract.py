"""Liannu 2.0 Python API 的判定与数据范围绑定契约。"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import pytest

from kongming.sqlfw import firewall, guard


def _report(verdict: str, *, code: str | None = None, reason: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {"verdict": verdict, "reason": reason}
    if code is not None:
        result["code"] = code
    return result


class _FakeLiannu:
    __version__ = "2.0.0-fake"

    def __init__(
        self,
        *,
        reports: list[dict[str, Any]] | None = None,
        guarded: dict[str, Any] | None = None,
    ) -> None:
        self.reports = reports or [_report("PASS")]
        self.guarded = guarded or {
            "status": "execute",
            "sql": "SELECT * FROM customer WHERE customer.create_by = :ds_0",
            "params": ["ds_0"],
        }
        self.checked: list[tuple[str, dict[str, Any]]] = []
        self.guard_calls: list[tuple[str, str, dict[str, Any]]] = []

    def Engine(self, dialect: str) -> _FakeLiannu:
        assert dialect == "postgres"
        return self

    def Policy(self, doc: dict[str, Any], *, dialect: str) -> dict[str, Any]:
        assert dialect == "postgres"
        return doc

    def self_check(self) -> bool:
        return True

    def check(self, sql: str, policy: dict[str, Any]) -> dict[str, Any]:
        self.checked.append((sql, policy))
        return self.reports.pop(0) if len(self.reports) > 1 else self.reports[0]

    def guard(self, sql: str, filter_spec: str, policy: dict[str, Any]) -> dict[str, Any]:
        self.guard_calls.append((sql, filter_spec, policy))
        return self.guarded


@pytest.fixture(autouse=True)
def _reset_guard() -> Generator[None]:
    guard.configure("builtin")
    yield
    guard.configure("builtin")


def test_primary_maps_v2_block_report_to_firewall_verdict() -> None:
    engine = _FakeLiannu(
        reports=[_report("BLOCKED", code="BLOCKED_ROOT", reason="BLOCKED_ROOT: delete")]
    )
    guard.configure("primary", engine=engine)

    verdict = firewall.check("SELECT * FROM customer")

    assert not verdict.passed
    assert verdict.reason == "BLOCKED_ROOT: delete"
    assert engine.checked[0][0] == "SELECT * FROM customer"


def test_shadow_mode_keeps_builtin_authoritative_for_v2_reports() -> None:
    engine = _FakeLiannu(reports=[_report("BLOCKED", code="BLOCKED_ROOT", reason="blocked")])
    guard.configure("shadow", engine=engine)

    verdict = firewall.check("SELECT * FROM customer")

    assert verdict.passed
    assert engine.checked
    assert guard.snapshot_stats()["mismatch_total"] >= 1


def test_general_firewall_keeps_reserved_objects_as_a_separate_check() -> None:
    engine = _FakeLiannu(reports=[_report("PASS"), _report("PASS")])
    guard.configure("primary", engine=engine)

    assert firewall.check("SELECT * FROM user_prefs").passed
    reserved = firewall.check_reserved_tables("SELECT * FROM user_prefs")

    assert not reserved.passed
    assert reserved.reason is not None
    assert reserved.reason.startswith("RESERVED_TABLE")


@pytest.mark.parametrize(
    ("filter_type", "column", "values", "expected_filter"),
    [
        ("USER_EQ", "create_by", ["u-1"], "create_by:eq"),
        ("DEPT_IN", "dept_id", ["d-1", "d-2"], "dept_id:in:2"),
    ],
)
def test_primary_guard_preserves_parameter_names_and_values(
    filter_type: str,
    column: str,
    values: list[str],
    expected_filter: str,
) -> None:
    parameter_names = [f"ds_{index}" for index in range(len(values))]
    engine = _FakeLiannu(
        guarded={
            "status": "execute",
            "sql": "SELECT * FROM customer WHERE customer.create_by = :ds_0",
            "params": parameter_names,
        }
    )
    guard.configure("primary", engine=engine)

    sql, params = guard.parse_guarded("SELECT * FROM customer").apply_filter(
        filter_type, column, values
    )

    assert engine.guard_calls[0][1] == expected_filter
    assert ":km_ds_0" in sql
    assert params == {f"km_ds_{index}": value for index, value in enumerate(values)}


def test_primary_guard_rejection_does_not_fall_back_to_unfiltered_sql() -> None:
    engine = _FakeLiannu(
        guarded={
            "status": "blocked",
            "verdict": "BLOCKED",
            "code": "SCOPE_NOT_APPLIED",
            "reason": "scope could not be applied",
        }
    )
    guard.configure("primary", engine=engine)

    with pytest.raises(ValueError, match="SCOPE_NOT_APPLIED"):
        guard.parse_guarded("SELECT * FROM customer").apply_filter("USER_EQ", "create_by", ["u-1"])

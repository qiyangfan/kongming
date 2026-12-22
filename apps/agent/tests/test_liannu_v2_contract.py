"""Agent 面对 Liannu 2.0 报告的模式与只读判定契约。"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import pytest

from kongming_agent import sqlguard


class _FakeLiannu:
    __version__ = "3.0.0-fake"

    def __init__(self, report: dict[str, Any]) -> None:
        self.report = report
        self.checked: list[tuple[str, dict[str, Any]]] = []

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
        return self.report


@pytest.fixture(autouse=True)
def _reset() -> Generator[None]:
    sqlguard.configure("builtin")
    yield
    sqlguard.configure("builtin")


def test_primary_uses_v2_report_and_marks_write_as_permission_block() -> None:
    engine = _FakeLiannu(
        {
            "verdict": "BLOCKED",
            "code": "BLOCKED_ROOT",
            "reason": "BLOCKED_ROOT: delete",
            "findings": [],
        }
    )
    sqlguard.configure("primary", engine=engine)

    result = sqlguard.validate("SELECT * FROM customer")

    assert not result.passed
    assert result.permission_block
    assert result.reason.startswith("BLOCKED_ROOT")
    assert engine.checked[0][0] == "SELECT * FROM customer"


def test_shadow_keeps_sqlglot_authoritative_for_v2_mismatch() -> None:
    engine = _FakeLiannu(
        {
            "verdict": "BLOCKED",
            "code": "BLOCKED_ROOT",
            "reason": "BLOCKED_ROOT: delete",
            "findings": [],
        }
    )
    sqlguard.configure("shadow", engine=engine)

    result = sqlguard.validate("SELECT * FROM customer")

    assert result.passed
    assert engine.checked
    assert sqlguard.snapshot_stats()["mismatch_total"] >= 1


def test_startup_self_check_accepts_v2_boolean_result() -> None:
    engine = _FakeLiannu(
        {
            "verdict": "PASS",
            "reason": "",
            "findings": [],
        }
    )

    assert sqlguard.startup_self_check("shadow", engine=engine)
    assert sqlguard.effective_mode() == "shadow"

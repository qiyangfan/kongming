"""Agent 的 SQLGlot 回退与 Liannu 2.0 只读根保持一致。"""

from sqlglot import exp

from kongming_agent import sqlguard


def test_readonly_roots_are_the_agent_fallback_set() -> None:
    assert (exp.Select, exp.Union, exp.Subquery) == sqlguard._READONLY_ROOTS  # pyright: ignore[reportPrivateUsage]

"""SQL 防火墙判定结果( Verdict )与公开 API 常量转发。

独立模块承载 Verdict,使依赖保持单向:guard→firewall→纯规则体,
firewall 不再反向 import guard(历史循环依赖由本下沉消除)。
"""

from kongming.sqlfw import liannu_policy as _policy

# Kongming 策略由 liannu_policy 单点定义;此处维持现有消费方引用。
RESERVED_TABLE_PREFIXES = _policy.RESERVED_TABLE_PREFIXES
RESERVED_TABLE_NAMES = _policy.RESERVED_TABLE_NAMES
RESERVED_SCHEMA_NAMES = _policy.RESERVED_SCHEMA_NAMES


class Verdict:
    """防火墙单闸判定结果:passed=通过;未过时 reason 为稳定拒绝码。"""

    def __init__(self, passed: bool, reason: str | None = None) -> None:
        self.passed = passed
        self.reason = reason

    def __repr__(self) -> str:  # 便于测试断言
        return f"Verdict(passed={self.passed}, reason={self.reason!r})"

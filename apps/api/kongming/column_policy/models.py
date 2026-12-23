"""列级权限与脱敏的领域模型和规则校验。"""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ColumnTag:
    tenant_id: str
    datasource_key: str
    schema_name: str
    table_name: str
    column_name: str
    tags: tuple[str, ...]

    @property
    def identity(self) -> tuple[str, str, str, str, str]:
        """返回租户、数据源和列的唯一定位信息。"""
        return (
            self.tenant_id,
            self.datasource_key,
            self.schema_name,
            self.table_name,
            self.column_name,
        )


@dataclass(frozen=True)
class ColumnRule:
    id: str
    tenant_id: str
    datasource_key: str
    name: str
    rule_doc: dict[str, Any]
    status: str

    @property
    def active(self) -> bool:
        """判断规则是否启用。"""
        return self.status == "ACTIVE"

    @property
    def active_policy_docs(self) -> tuple[dict[str, Any], ...]:
        """停用规则不进入执行策略。"""
        return (self.rule_doc,) if self.active else ()


def validate_rule_doc(
    rule_doc: dict[str, Any],
    *,
    max_complexity: int | None = None,
    max_in_values: int | None = None,
) -> None:
    """使用连弩策略构造器校验列规则及执行限额。"""
    from typing import cast

    import liannu

    module = cast(Any, liannu)
    try:
        module.Policy(
            {
                "column_rules": [rule_doc],
                "max_complexity": max_complexity,
                "max_in_values": max_in_values,
            },
            dialect="postgres",
        )
    except (module.InputError, module.PolicyError) as exc:
        raise ValueError(str(exc)) from None

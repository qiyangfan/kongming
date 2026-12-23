from __future__ import annotations

import pytest

from kongming.column_policy.models import ColumnRule, ColumnTag, validate_rule_doc
from kongming.sqlfw.liannu_policy import firewall_column_policy_doc


def test_column_tag_identity_is_datasource_and_column_scoped() -> None:
    first = ColumnTag("t1", "ds", "public", "users", "email", ("pii",))
    second = ColumnTag("t1", "ds", "public", "users", "email", ("sensitive",))
    assert first.identity == second.identity


def test_column_rule_doc_is_validated_by_liannu_policy() -> None:
    validate_rule_doc({"select": {"kind": "tag", "tag": "pii"}, "action": {"kind": "deny"}})
    with pytest.raises(ValueError):
        validate_rule_doc({"select": {"kind": "tag", "tag": "pii"}, "action": {"kind": "unknown"}})


def test_policy_document_uses_minimum_of_active_rule_limits() -> None:
    rule_doc = {"select": {"kind": "tag", "tag": "pii"}, "action": {"kind": "deny"}}
    policy = firewall_column_policy_doc(
        [
            {"rule_doc": rule_doc, "max_complexity": 8, "max_in_values": 5},
            {"rule_doc": rule_doc, "max_complexity": 3, "max_in_values": None},
        ]
    )
    assert policy["column_rules"] == [rule_doc, rule_doc]
    assert policy["max_complexity"] == 3
    assert policy["max_in_values"] == 5

    rule = ColumnRule(
        "id",
        "t1",
        "ds",
        "deny pii",
        {"select": {"kind": "tag", "tag": "pii"}, "action": {"kind": "deny"}},
        "DISABLED",
    )
    assert not rule.active
    assert rule.active_policy_docs == ()

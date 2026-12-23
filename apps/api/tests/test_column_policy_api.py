# pyright: reportPrivateUsage=false
from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.test_chat_query import _auth, _default_tenant_id
from tests.test_rag_admin import _admin_token


async def test_column_policy_api_validates_and_manages_rules_and_tags(
    client: AsyncClient, session: AsyncSession
) -> None:
    token = await _admin_token(client, session)
    tenant_id = await _default_tenant_id(session)
    headers = _auth(token)
    base = "/system/datasource/default/column-policy"

    tag = await client.put(
        f"{base}/tags",
        headers=headers,
        json={
            "tenant_id": tenant_id,
            "schema_name": "tenant_default",
            "table_name": "users",
            "column_name": "email",
            "tags": ["pii", "pii"],
        },
    )
    assert tag.status_code == 204, tag.text
    listed_tags = await client.get(f"{base}/tags", params={"tenant_id": tenant_id}, headers=headers)
    assert listed_tags.status_code == 200
    assert listed_tags.json()[0]["tags"] == ["pii"]

    invalid = await client.post(
        f"{base}/rules",
        headers=headers,
        json={
            "tenant_id": tenant_id,
            "name": "bad",
            "rule_doc": {"select": {"kind": "tag", "tag": "pii"}, "action": {"kind": "invalid"}},
        },
    )
    assert invalid.status_code == 400
    assert "COLUMN_RULE_INVALID" in invalid.json()["detail"]

    created = await client.post(
        f"{base}/rules",
        headers=headers,
        json={
            "tenant_id": tenant_id,
            "name": "deny pii",
            "rule_doc": {"select": {"kind": "tag", "tag": "pii"}, "action": {"kind": "deny"}},
            "max_complexity": 12,
            "max_in_values": 5,
        },
    )
    assert created.status_code == 201, created.text
    rule_id = created.json()["id"]
    updated = await client.put(
        f"{base}/rules/{rule_id}",
        headers=headers,
        json={
            "tenant_id": tenant_id,
            "name": "renamed pii rule",
            "rule_doc": {"select": {"kind": "tag", "tag": "pii"}, "action": {"kind": "deny"}},
            "max_complexity": 12,
            "max_in_values": 5,
        },
    )
    assert updated.status_code == 204, updated.text
    invalid_update = await client.put(
        f"{base}/rules/{rule_id}",
        headers=headers,
        json={
            "tenant_id": tenant_id,
            "name": "invalid update",
            "rule_doc": {"select": {"kind": "tag", "tag": "pii"}, "action": {"kind": "bad"}},
        },
    )
    assert invalid_update.status_code == 400
    status = await client.put(
        f"{base}/rules/{rule_id}/status",
        headers=headers,
        json={"tenant_id": tenant_id, "status": "DISABLED"},
    )
    assert status.status_code == 204
    listed_rules = await client.get(
        f"{base}/rules", params={"tenant_id": tenant_id}, headers=headers
    )
    assert listed_rules.json()[0]["status"] == "DISABLED"
    assert listed_rules.json()[0]["max_complexity"] == 12
    assert listed_rules.json()[0]["max_in_values"] == 5
    deleted = await client.delete(
        f"{base}/rules/{rule_id}", params={"tenant_id": tenant_id}, headers=headers
    )
    assert deleted.status_code == 204


@pytest.mark.parametrize("field", ["max_complexity", "max_in_values"])
async def test_column_policy_api_rejects_limit_above_integer_range(
    field: str, client: AsyncClient, session: AsyncSession
) -> None:
    token = await _admin_token(client, session)
    tenant_id = await _default_tenant_id(session)
    response = await client.post(
        "/system/datasource/default/column-policy/rules",
        headers=_auth(token),
        json={
            "tenant_id": tenant_id,
            "name": "oversized limit",
            "rule_doc": {
                "select": {"kind": "column_pattern", "pattern": "*"},
                "action": {"kind": "deny"},
            },
            field: 2_147_483_648,
        },
    )
    assert response.status_code == 422


async def test_column_policy_api_rejects_inactive_tenant(
    client: AsyncClient, session: AsyncSession
) -> None:
    token = await _admin_token(client, session)
    response = await client.get(
        "/system/datasource/default/column-policy/tags",
        params={"tenant_id": "00000000-0000-0000-0000-000000000000"},
        headers=_auth(token),
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "DATASOURCE_INVALID"

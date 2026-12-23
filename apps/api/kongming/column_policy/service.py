"""列标签与列规则用例。"""

import json
from typing import Any

from kongming.column_policy.models import validate_rule_doc
from kongming.column_policy.ports import ColumnPolicyEvictor, ColumnPolicyRepo
from kongming.uuid7 import uuid7


class ColumnPolicyService:
    """编排列标签和列规则的校验、存取与缓存失效。"""

    def __init__(self, repo: ColumnPolicyRepo, evict: ColumnPolicyEvictor) -> None:
        self._repo = repo
        self._evict = evict

    async def list_tags(self, tenant_id: str, datasource_key: str) -> list[dict[str, Any]]:
        """列出指定租户和数据源的标签。"""
        return await self._repo.list_tags(tenant_id, datasource_key)

    async def save_tag(self, tenant_id: str, datasource_key: str, item: dict[str, Any]) -> None:
        """校验并保存标签，随后清除对应目录缓存。"""
        tags = tuple(dict.fromkeys(str(tag).strip() for tag in item["tags"] if str(tag).strip()))
        if not tags:
            raise ValueError("COLUMN_TAG_REQUIRED")
        await self._repo.upsert_tag(tenant_id, datasource_key, {**item, "tags": list(tags)})
        await self._repo.commit()
        await self._evict(datasource_key)

    async def delete_tag(self, tenant_id: str, datasource_key: str, tag_id: str) -> bool:
        """删除列标签并清除对应目录缓存。"""
        found = await self._repo.delete_tag(tenant_id, datasource_key, tag_id)
        if found:
            await self._repo.commit()
            await self._evict(datasource_key)
        return found

    async def list_rules(self, tenant_id: str, datasource_key: str) -> list[dict[str, Any]]:
        """列出指定租户和数据源的规则。"""
        return await self._repo.list_rules(tenant_id, datasource_key)

    async def save_rule(
        self,
        tenant_id: str,
        datasource_key: str,
        name: str,
        rule_doc: dict[str, Any],
        max_complexity: int | None = None,
        max_in_values: int | None = None,
    ) -> str:
        """先由连弩校验规则和限额，再保存并清除对应目录缓存。"""
        validate_rule_doc(rule_doc, max_complexity=max_complexity, max_in_values=max_in_values)
        rule_id = await self._repo.save_rule(
            tenant_id,
            datasource_key,
            {
                "id": str(uuid7()),
                "name": name,
                "rule_doc": json.dumps(rule_doc),
                "max_complexity": max_complexity,
                "max_in_values": max_in_values,
            },
        )
        await self._repo.commit()
        await self._evict(datasource_key)
        return rule_id

    async def update_rule(
        self,
        tenant_id: str,
        datasource_key: str,
        rule_id: str,
        name: str,
        rule_doc: dict[str, Any],
        max_complexity: int | None = None,
        max_in_values: int | None = None,
    ) -> bool:
        """先由连弩校验规则和限额，再更新并清除对应目录缓存。"""
        validate_rule_doc(rule_doc, max_complexity=max_complexity, max_in_values=max_in_values)
        found = await self._repo.update_rule(
            tenant_id,
            datasource_key,
            rule_id,
            {
                "name": name,
                "rule_doc": json.dumps(rule_doc),
                "max_complexity": max_complexity,
                "max_in_values": max_in_values,
            },
        )
        if found:
            await self._repo.commit()
            await self._evict(datasource_key)
        return found

    async def set_rule_status(
        self, tenant_id: str, datasource_key: str, rule_id: str, status: str
    ) -> bool:
        """启停规则并清除对应目录缓存。"""
        if status not in {"ACTIVE", "DISABLED"}:
            raise ValueError("COLUMN_RULE_STATUS_INVALID")
        found = await self._repo.set_rule_status(tenant_id, datasource_key, rule_id, status)
        if found:
            await self._repo.commit()
            await self._evict(datasource_key)
        return found

    async def delete_rule(self, tenant_id: str, datasource_key: str, rule_id: str) -> bool:
        """删除列规则并清除对应目录缓存。"""
        found = await self._repo.delete_rule(tenant_id, datasource_key, rule_id)
        if found:
            await self._repo.commit()
            await self._evict(datasource_key)
        return found

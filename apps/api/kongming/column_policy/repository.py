"""列标签与列规则持久化。"""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.uuid7 import uuid7


class SqlColumnPolicyRepo:
    """实现列级策略的数据库访问。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def commit(self) -> None:
        """提交列级策略变更。"""
        await self._session.commit()

    async def delete_by_datasource(self, tenant_id: str, datasource_key: str) -> None:
        """清除已删除数据源下的所有列级策略。"""
        params = {"t": tenant_id, "d": datasource_key}
        await self._session.execute(
            text(
                "DELETE FROM public.sys_datasource_column_rule "
                "WHERE tenant_id=:t AND datasource_key=:d"
            ),
            params,
        )
        await self._session.execute(
            text(
                "DELETE FROM public.sys_datasource_column_tag "
                "WHERE tenant_id=:t AND datasource_key=:d"
            ),
            params,
        )

    async def list_tags(self, tenant_id: str, datasource_key: str) -> list[dict[str, Any]]:
        """列出租户数据源的列标签。"""
        rows = (
            (
                await self._session.execute(
                    text(
                        "SELECT id, schema_name, table_name, column_name, tags "
                        "FROM public.sys_datasource_column_tag "
                        "WHERE tenant_id=:t AND datasource_key=:d "
                        "ORDER BY schema_name, table_name, column_name"
                    ),
                    {"t": tenant_id, "d": datasource_key},
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    async def upsert_tag(self, tenant_id: str, datasource_key: str, item: dict[str, Any]) -> None:
        """按租户、数据源和列唯一键新增或替换标签。"""
        await self._session.execute(
            text(
                "INSERT INTO public.sys_datasource_column_tag "
                "(id, tenant_id, datasource_key, schema_name, table_name, column_name, tags) "
                "VALUES (:i, :t, :d, :s, :tb, :c, :tags) "
                "ON CONFLICT (tenant_id, datasource_key, schema_name, table_name, column_name) "
                "DO UPDATE SET tags=EXCLUDED.tags, updated_at=now()"
            ),
            {
                "i": str(uuid7()),
                "t": tenant_id,
                "d": datasource_key,
                "s": item["schema_name"],
                "tb": item["table_name"],
                "c": item["column_name"],
                "tags": item["tags"],
            },
        )

    async def delete_tag(self, tenant_id: str, datasource_key: str, tag_id: str) -> bool:
        """按租户与数据源范围删除标签。"""
        result = await self._session.execute(
            text(
                "DELETE FROM public.sys_datasource_column_tag "
                "WHERE id=:i AND tenant_id=:t AND datasource_key=:d RETURNING id"
            ),
            {"i": tag_id, "t": tenant_id, "d": datasource_key},
        )
        return result.scalar_one_or_none() is not None

    async def list_rules(self, tenant_id: str, datasource_key: str) -> list[dict[str, Any]]:
        """列出租户数据源的列规则。"""
        rows = (
            (
                await self._session.execute(
                    text(
                        "SELECT id, name, rule_doc, max_complexity, max_in_values, status, "
                        "created_at, updated_at "
                        "FROM public.sys_datasource_column_rule "
                        "WHERE tenant_id=:t AND datasource_key=:d ORDER BY created_at, id"
                    ),
                    {"t": tenant_id, "d": datasource_key},
                )
            )
            .mappings()
            .all()
        )
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            if isinstance(item["rule_doc"], str):
                item["rule_doc"] = json.loads(item["rule_doc"])
            result.append(item)
        return result

    async def save_rule(self, tenant_id: str, datasource_key: str, item: dict[str, Any]) -> str:
        """插入经领域层校验的策略文档。"""
        await self._session.execute(
            text(
                "INSERT INTO public.sys_datasource_column_rule "
                "(id, tenant_id, datasource_key, name, rule_doc, max_complexity, max_in_values) "
                "VALUES (:i, :t, :d, :n, CAST(:doc AS jsonb), :mc, :mi)"
            ),
            {
                "i": item["id"],
                "t": tenant_id,
                "d": datasource_key,
                "n": item["name"],
                "doc": item["rule_doc"],
                "mc": item["max_complexity"],
                "mi": item["max_in_values"],
            },
        )
        return str(item["id"])

    async def update_rule(
        self, tenant_id: str, datasource_key: str, rule_id: str, item: dict[str, Any]
    ) -> bool:
        """更新经领域层校验的规则名称与策略文档。"""
        result = await self._session.execute(
            text(
                "UPDATE public.sys_datasource_column_rule "
                "SET name=:n, rule_doc=CAST(:doc AS jsonb), max_complexity=:mc, "
                "max_in_values=:mi, updated_at=now() "
                "WHERE id=:i AND tenant_id=:t AND datasource_key=:d RETURNING id"
            ),
            {
                "n": item["name"],
                "doc": item["rule_doc"],
                "mc": item["max_complexity"],
                "mi": item["max_in_values"],
                "i": rule_id,
                "t": tenant_id,
                "d": datasource_key,
            },
        )
        return result.scalar_one_or_none() is not None

    async def set_rule_status(
        self, tenant_id: str, datasource_key: str, rule_id: str, status: str
    ) -> bool:
        """在租户和数据源范围内启停规则。"""
        result = await self._session.execute(
            text(
                "UPDATE public.sys_datasource_column_rule SET status=:s, updated_at=now() "
                "WHERE id=:i AND tenant_id=:t AND datasource_key=:d RETURNING id"
            ),
            {"s": status, "i": rule_id, "t": tenant_id, "d": datasource_key},
        )
        return result.scalar_one_or_none() is not None

    async def delete_rule(self, tenant_id: str, datasource_key: str, rule_id: str) -> bool:
        """在租户和数据源范围内删除规则。"""
        result = await self._session.execute(
            text(
                "DELETE FROM public.sys_datasource_column_rule "
                "WHERE id=:i AND tenant_id=:t AND datasource_key=:d RETURNING id"
            ),
            {"i": rule_id, "t": tenant_id, "d": datasource_key},
        )
        return result.scalar_one_or_none() is not None

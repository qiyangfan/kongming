"""列策略评测的临时 API 配置与清理。"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import quote

from httpx import AsyncClient
from sqlalchemy import text

from kongming.datasource.models import InvalidDatasourceKey, validate_key
from kongming.db import get_engine

_SHARED_EVAL_SOURCES = frozenset({"sakila", "olist"})


def ensure_dedicated_datasource(datasource_key: str) -> str:
    """拒绝空数据源键及会污染现有评测集的数据源。"""
    key = datasource_key
    try:
        validate_key(key)
    except InvalidDatasourceKey as exc:
        raise ValueError("列策略评测必须使用合法的独立数据源键") from exc
    if key in _SHARED_EVAL_SOURCES:
        raise ValueError("列策略评测必须使用独立数据源，不能使用 sakila 或 olist")
    return key


def _base(datasource_key: str) -> str:
    return f"/system/datasource/{quote(datasource_key, safe='')}/column-policy"


def _payload(response: Any, expected: set[int]) -> Any:
    if response.status_code not in expected:
        try:
            detail = response.json().get("detail", response.text)
        except ValueError:
            detail = response.text
        raise RuntimeError(f"列策略评测配置失败({response.status_code}): {detail}")
    if response.status_code == 204:
        return None
    return response.json()


@asynccontextmanager
async def fixture_source_lock(datasource_key: str, tenant_id: str) -> AsyncGenerator[None]:
    """串行化同一租户和数据源的评测，等待期间不保留数据库事务。"""
    lock_key = f"kongming:column-policy-eval:{tenant_id}:{datasource_key}"
    lock_attempted = False
    async with get_engine().connect() as connection:
        try:
            lock_attempted = True
            await connection.execute(
                text("SELECT pg_advisory_lock(hashtextextended(:key, 0))"),
                {"key": lock_key},
            )
            await connection.commit()
            yield
        finally:
            if lock_attempted:
                try:
                    if connection.in_transaction():
                        await connection.rollback()
                    await connection.execute(
                        text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"),
                        {"key": lock_key},
                    )
                    await connection.commit()
                except BaseException:
                    await connection.invalidate()
                    raise


@asynccontextmanager
async def installed_tags(
    client: AsyncClient, *, datasource_key: str, tenant_id: str, tag: dict[str, Any]
) -> AsyncGenerator[None]:
    """安装题集列标签，并在退出时只删除本轮新增的标签行。"""
    key = ensure_dedicated_datasource(datasource_key)
    base = _base(key)
    params = {"tenant_id": tenant_id}
    coordinates = {
        "schema_name": tag["schema_name"],
        "table_name": tag["table_name"],
        "column_name": tag["column_name"],
    }
    before = _payload(await client.get(f"{base}/tags", params=params), {200})
    existing = [
        item
        for item in before
        if all(item.get(field) == value for field, value in coordinates.items())
    ]
    if existing:
        raise RuntimeError("列策略评测目标列已有标签，拒绝覆盖")
    before_ids = {item["id"] for item in before}
    created_ids: set[str] = set()
    try:
        _payload(
            await client.put(
                f"{base}/tags", json={"tenant_id": tenant_id, **coordinates, "tags": tag["tags"]}
            ),
            {204},
        )
        after = _payload(await client.get(f"{base}/tags", params=params), {200})
        created_ids.update(
            item["id"]
            for item in after
            if item["id"] not in before_ids
            and all(item.get(field) == value for field, value in coordinates.items())
        )
        if len(created_ids) != 1:
            raise RuntimeError("列策略评测未能唯一识别新增标签")
        yield
    finally:
        if not created_ids:
            after = _payload(await client.get(f"{base}/tags", params=params), {200})
            created_ids.update(
                item["id"]
                for item in after
                if item["id"] not in before_ids
                and all(item.get(field) == value for field, value in coordinates.items())
            )
        for tag_id in created_ids:
            _payload(await client.delete(f"{base}/tags/{tag_id}", params=params), {204, 404})


@asynccontextmanager
async def installed_rule(
    client: AsyncClient,
    *,
    datasource_key: str,
    tenant_id: str,
    name: str,
    rule_doc: dict[str, Any],
) -> AsyncGenerator[str]:
    """安装单条列规则，并在退出时仅删除本轮创建的规则。"""
    key = ensure_dedicated_datasource(datasource_key)
    base = _base(key)
    params = {"tenant_id": tenant_id}
    before = _payload(await client.get(f"{base}/rules", params=params), {200})
    before_ids = {item["id"] for item in before}
    if any(item.get("name") == name for item in before):
        raise RuntimeError("列策略评测规则名已存在，拒绝覆盖")
    rule_id: str | None = None
    try:
        created = _payload(
            await client.post(
                f"{base}/rules",
                json={"tenant_id": tenant_id, "name": name, "rule_doc": rule_doc},
            ),
            {201},
        )
        rule_id = str(created["id"])
        yield rule_id
    finally:
        if rule_id is None:
            after = _payload(await client.get(f"{base}/rules", params=params), {200})
            created_ids = {
                str(item["id"])
                for item in after
                if item["id"] not in before_ids and item.get("name") == name
            }
        else:
            created_ids = {rule_id}
        for created_id in created_ids:
            _payload(await client.delete(f"{base}/rules/{created_id}", params=params), {204, 404})

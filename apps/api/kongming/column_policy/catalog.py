"""从执行目标库只读生成 Liannu 目录，并按租户和数据源缓存。

模块定位说明:本模块是 column_policy 域内的基础设施编排层——持有
AsyncEngine/AsyncSession 并直接构造 SqlColumnPolicyRepo,属领域分层
(router→service→models→repository)之外的例外位。测试通过
monkeypatch catalog.SqlColumnPolicyRepo / catalog.fetch_fk_pairs
注入替身,这两个名字必须保留在本模块命名空间。
"""

import asyncio
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from kongming.column_policy.repository import SqlColumnPolicyRepo
from kongming.semantic.introspection import fetch_fk_pairs

_CATALOGS: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_GENERATIONS: dict[str, int] = {}
_CACHE_TTL = 60.0
_LOCK = asyncio.Lock()


class CatalogInvalidated(RuntimeError):
    """数据源在目录读取期间变更,丢弃旧连接读出的目录。"""


async def evict_datasource(datasource_key: str) -> None:
    """清除指定数据源在所有租户下的目录缓存。"""
    async with _LOCK:
        _GENERATIONS[datasource_key] = _GENERATIONS.get(datasource_key, 0) + 1
        for key in [key for key in _CATALOGS if key[1] == datasource_key]:
            _CATALOGS.pop(key, None)


async def build_catalog(
    session: AsyncSession,
    engine: AsyncEngine,
    *,
    tenant_id: str,
    datasource_key: str,
    schemas: list[str],
) -> dict[str, Any]:
    """读取或构建目录，并确保失效后的旧构建不会写回缓存。"""
    key = (tenant_id, datasource_key)
    while True:
        async with _LOCK:
            cached = _CATALOGS.get(key)
            if cached is not None and cached[0] > time.monotonic():
                return cached[1]
            generation = _GENERATIONS.get(datasource_key, 0)

        document = await _read_catalog(
            session,
            engine,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            schemas=schemas,
        )
        async with _LOCK:
            if _GENERATIONS.get(datasource_key, 0) != generation:
                raise CatalogInvalidated("CATALOG_INVALIDATED")
            _CATALOGS[key] = (time.monotonic() + _CACHE_TTL, document)
            return document


async def _read_catalog(
    session: AsyncSession,
    engine: AsyncEngine,
    *,
    tenant_id: str,
    datasource_key: str,
    schemas: list[str],
) -> dict[str, Any]:
    """读取列、主键、外键与标签；失败对象标为不完整并保留已读内容。"""
    tags = await SqlColumnPolicyRepo(session).list_tags(tenant_id, datasource_key)
    tag_map = {
        (str(row["schema_name"]), str(row["table_name"]), str(row["column_name"])): list(
            row["tags"]
        )
        for row in tags
    }
    catalog_schemas: list[dict[str, Any]] = []
    try:
        async with engine.connect() as conn:
            fk_pairs = await fetch_fk_pairs(conn, schemas=schemas)
            foreign_keys: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
            for fk in fk_pairs:
                key = (
                    str(fk["source_table"]),
                    str(fk["target_table"]),
                    str(fk["constraint_name"]),
                )
                foreign_keys.setdefault(key, []).append(fk)
            for schema_name in schemas:
                try:
                    rows = (
                        (
                            await conn.execute(
                                text(
                                    "SELECT table_name, column_name, data_type, is_nullable "
                                    "FROM information_schema.columns "
                                    "WHERE table_schema=:s ORDER BY table_name, ordinal_position"
                                ),
                                {"s": schema_name},
                            )
                        )
                        .mappings()
                        .all()
                    )
                    tables: dict[str, dict[str, Any]] = {}
                    for row in rows:
                        table_name = str(row["table_name"])
                        table = tables.setdefault(
                            table_name,
                            {
                                "name": table_name,
                                "complete": True,
                                "columns": [],
                                "foreign_keys": [],
                            },
                        )
                        table["columns"].append(
                            {
                                "name": str(row["column_name"]),
                                "type": str(row["data_type"]),
                                "nullable": row["is_nullable"] == "YES",
                                "tags": tag_map.get(
                                    (schema_name, table_name, str(row["column_name"])), []
                                ),
                            }
                        )
                    primary_keys = (
                        (
                            await conn.execute(
                                text(
                                    "SELECT tc.table_name, kcu.column_name "
                                    "FROM information_schema.table_constraints tc "
                                    "JOIN information_schema.key_column_usage kcu "
                                    "ON tc.constraint_name=kcu.constraint_name "
                                    "AND tc.table_schema=kcu.table_schema "
                                    "WHERE tc.constraint_type='PRIMARY KEY' AND tc.table_schema=:s "
                                    "ORDER BY tc.table_name, kcu.ordinal_position"
                                ),
                                {"s": schema_name},
                            )
                        )
                        .mappings()
                        .all()
                    )
                    for row in primary_keys:
                        primary_table = tables.get(str(row["table_name"]))
                        if primary_table is not None:
                            primary_table.setdefault("primary_key", []).append(
                                str(row["column_name"])
                            )
                    for (source, target, _constraint), pairs in foreign_keys.items():
                        source_schema, source_table = source.split(".", 1)
                        if source_schema != schema_name or source_table not in tables:
                            continue
                        target_schema, target_table = target.split(".", 1)
                        ordered_pairs = sorted(pairs, key=lambda fk: int(fk["ordinal"]))
                        tables[source_table]["foreign_keys"].append(
                            {
                                "columns": [str(fk["left_col"]) for fk in ordered_pairs],
                                "ref_schema": target_schema,
                                "ref_table": target_table,
                                "ref_columns": [str(fk["right_col"]) for fk in ordered_pairs],
                                "cardinality": "many_to_one",
                            }
                        )
                    catalog_schemas.append(
                        {"name": schema_name, "complete": True, "tables": list(tables.values())}
                    )
                except SQLAlchemyError:
                    catalog_schemas.append({"name": schema_name, "complete": False, "tables": []})
    except SQLAlchemyError:
        catalog_schemas = [{"name": name, "complete": False, "tables": []} for name in schemas]

    document: dict[str, Any] = {
        "version": 1,
        "dialect": "postgres",
        "case_sensitive": False,
        "default_schema": schemas[0] if schemas else None,
        "search_path": schemas,
        "schemas": catalog_schemas,
    }
    return document

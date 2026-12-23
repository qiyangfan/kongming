from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from kongming.column_policy import catalog as catalog_module
from kongming.db import get_engine


class _Rows:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _Rows:
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows


class _Connection:
    def __init__(self) -> None:
        self.queries = 0

    async def __aenter__(self) -> _Connection:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def execute(self, statement: object, _params: object) -> _Rows:
        self.queries += 1
        sql = str(statement)
        if "table_constraints" in sql:
            return _Rows([{"table_name": "users", "column_name": "id"}])
        return _Rows(
            [
                {
                    "table_name": "users",
                    "column_name": "id",
                    "data_type": "uuid",
                    "is_nullable": "NO",
                }
            ]
        )


class _Engine:
    def __init__(self) -> None:
        self.connection = _Connection()

    def connect(self) -> _Connection:
        return self.connection


class _Repo:
    def __init__(self, _session: object) -> None:
        pass

    async def list_tags(self, _tenant_id: str, _datasource_key: str) -> list[dict[str, Any]]:
        return [
            {
                "schema_name": "tenant_a",
                "table_name": "users",
                "column_name": "id",
                "tags": ["identity"],
            }
        ]


@pytest.mark.asyncio
async def test_catalog_merges_tags_keys_and_reuses_then_evicts_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = _Engine()
    monkeypatch.setattr(catalog_module, "SqlColumnPolicyRepo", _Repo)

    async def fake_fetch_fk_pairs(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [
            {
                "source_table": "tenant_a.users",
                "target_table": "tenant_a.org",
                "left_col": "tenant_id",
                "right_col": "tenant_id",
                "constraint_name": "users_org_fk",
                "ordinal": 1,
            },
            {
                "source_table": "tenant_a.users",
                "target_table": "tenant_a.org",
                "left_col": "org_id",
                "right_col": "id",
                "constraint_name": "users_org_fk",
                "ordinal": 2,
            },
        ]

    monkeypatch.setattr(catalog_module, "fetch_fk_pairs", fake_fetch_fk_pairs)
    session = cast(AsyncSession, SimpleNamespace())
    first = await catalog_module.build_catalog(
        session,
        cast(AsyncEngine, engine),
        tenant_id="tenant-a",
        datasource_key="default",
        schemas=["tenant_a"],
    )
    second = await catalog_module.build_catalog(
        session,
        cast(AsyncEngine, engine),
        tenant_id="tenant-a",
        datasource_key="default",
        schemas=["tenant_a"],
    )
    table = first["schemas"][0]["tables"][0]
    assert table["primary_key"] == ["id"]
    assert table["foreign_keys"] == [
        {
            "columns": ["tenant_id", "org_id"],
            "ref_schema": "tenant_a",
            "ref_table": "org",
            "ref_columns": ["tenant_id", "id"],
            "cardinality": "many_to_one",
        }
    ]
    assert table["columns"][0]["tags"] == ["identity"]
    assert second is first
    assert engine.connection.queries == 2
    other_tenant = await catalog_module.build_catalog(
        session,
        cast(AsyncEngine, engine),
        tenant_id="tenant-b",
        datasource_key="default",
        schemas=["tenant_b"],
    )
    assert other_tenant is not first
    assert engine.connection.queries == 4
    await catalog_module.evict_datasource("default")
    await catalog_module.build_catalog(
        session,
        cast(AsyncEngine, engine),
        tenant_id="tenant-a",
        datasource_key="default",
        schemas=["tenant_a"],
    )
    assert engine.connection.queries == 6


@pytest.mark.asyncio
async def test_catalog_discards_rebuild_after_concurrent_eviction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = asyncio.Event()
    resume = asyncio.Event()
    calls = 0

    class _RacingRepo:
        def __init__(self, _session: object) -> None:
            pass

        async def list_tags(self, _tenant_id: str, _datasource_key: str) -> list[dict[str, Any]]:
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                await resume.wait()
                tag = "old"
            else:
                tag = "new"
            return [
                {
                    "schema_name": "tenant_race",
                    "table_name": "users",
                    "column_name": "id",
                    "tags": [tag],
                }
            ]

    monkeypatch.setattr(catalog_module, "SqlColumnPolicyRepo", _RacingRepo)

    async def no_fk_pairs(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(catalog_module, "fetch_fk_pairs", no_fk_pairs)
    session = cast(AsyncSession, SimpleNamespace())
    old_engine = cast(AsyncEngine, _Engine())
    new_engine = cast(AsyncEngine, _Engine())
    pending = asyncio.create_task(
        catalog_module.build_catalog(
            session,
            old_engine,
            tenant_id="tenant-race",
            datasource_key="race",
            schemas=["tenant_race"],
        )
    )
    await entered.wait()
    await catalog_module.evict_datasource("race")
    resume.set()
    with pytest.raises(RuntimeError, match="CATALOG_INVALIDATED"):
        await pending
    catalog = await catalog_module.build_catalog(
        session,
        new_engine,
        tenant_id="tenant-race",
        datasource_key="race",
        schemas=["tenant_race"],
    )
    assert catalog["schemas"][0]["tables"][0]["columns"][0]["tags"] == ["new"]
    assert calls == 2


@pytest.mark.asyncio
async def test_catalog_marks_failed_schema_incomplete(monkeypatch: pytest.MonkeyPatch) -> None:
    class _BrokenConnection(_Connection):
        async def execute(self, statement: object, _params: object) -> _Rows:
            from sqlalchemy.exc import OperationalError

            raise OperationalError("catalog", {}, RuntimeError("offline"))

    class _BrokenEngine:
        def connect(self) -> _BrokenConnection:
            return _BrokenConnection()

    monkeypatch.setattr(catalog_module, "SqlColumnPolicyRepo", _Repo)

    async def no_fk_pairs(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(catalog_module, "fetch_fk_pairs", no_fk_pairs)
    result = await catalog_module.build_catalog(
        cast(AsyncSession, SimpleNamespace()),
        cast(AsyncEngine, _BrokenEngine()),
        tenant_id="tenant-b",
        datasource_key="default",
        schemas=["tenant_b"],
    )
    assert result["schemas"] == [{"name": "tenant_b", "complete": False, "tables": []}]


@pytest.mark.asyncio
async def test_catalog_keeps_foreign_keys_separate_for_reused_constraint_names(
    session: AsyncSession,
) -> None:
    schema = f"catalog_fk_{uuid4().hex}"
    datasource_key = f"catalog_fk_{uuid4().hex[:8]}"
    tenant_id = str(uuid4())
    engine = get_engine()
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'CREATE TABLE "{schema}".parent_a (id integer PRIMARY KEY)'))
            await conn.execute(
                text(
                    f'CREATE TABLE "{schema}".parent_b ('
                    "left_id integer, right_id integer, PRIMARY KEY (left_id, right_id))"
                )
            )
            await conn.execute(
                text(
                    f'CREATE TABLE "{schema}".child_a ('
                    "parent_id integer, CONSTRAINT shared_fk FOREIGN KEY (parent_id) "
                    f'REFERENCES "{schema}".parent_a(id))'
                )
            )
            await conn.execute(
                text(
                    f'CREATE TABLE "{schema}".child_b ('
                    "parent_left integer, parent_right integer, "
                    "CONSTRAINT shared_fk FOREIGN KEY (parent_left, parent_right) "
                    f'REFERENCES "{schema}".parent_b(left_id, right_id))'
                )
            )
        catalog = await catalog_module.build_catalog(
            session,
            engine,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            schemas=[schema],
        )
        tables = {item["name"]: item for item in catalog["schemas"][0]["tables"]}
        assert tables["child_a"]["foreign_keys"] == [
            {
                "columns": ["parent_id"],
                "ref_schema": schema,
                "ref_table": "parent_a",
                "ref_columns": ["id"],
                "cardinality": "many_to_one",
            }
        ]
        assert tables["child_b"]["foreign_keys"] == [
            {
                "columns": ["parent_left", "parent_right"],
                "ref_schema": schema,
                "ref_table": "parent_b",
                "ref_columns": ["left_id", "right_id"],
                "cardinality": "many_to_one",
            }
        ]
    finally:
        await catalog_module.evict_datasource(datasource_key)
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))

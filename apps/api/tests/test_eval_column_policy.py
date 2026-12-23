from __future__ import annotations

import pytest
from httpx import AsyncClient, MockTransport, Request, Response

from evals.column_policy import runner
from evals.column_policy.runner import ensure_dedicated_datasource, installed_rule, installed_tags


class _FakeConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.active_transaction = False
        self.commits = 0
        self.invalidated = False

    async def __aenter__(self) -> _FakeConnection:
        return self

    async def __aexit__(self, *args: object) -> None:
        pass

    async def execute(self, statement: object, params: dict[str, str]) -> None:
        self.statements.append(str(statement))
        self.active_transaction = True

    async def commit(self) -> None:
        self.commits += 1
        self.active_transaction = False

    async def rollback(self) -> None:
        self.active_transaction = False

    async def invalidate(self) -> None:
        self.invalidated = True

    def begin(self) -> _FakeTransaction:
        return _FakeTransaction(self)

    def in_transaction(self) -> bool:
        return self.active_transaction


class _FakeTransaction:
    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection

    async def __aenter__(self) -> None:
        self.connection.active_transaction = True

    async def __aexit__(self, *args: object) -> None:
        self.connection.active_transaction = False


class _FakeEngine:
    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection

    def connect(self) -> _FakeConnection:
        return self.connection


@pytest.mark.parametrize("key", ["sakila", "olist"])
def test_column_policy_eval_rejects_shared_eval_datasource(key: str) -> None:
    with pytest.raises(ValueError, match="独立数据源"):
        ensure_dedicated_datasource(key)


async def test_rule_fixture_cleans_only_the_created_rule() -> None:
    deleted: list[str] = []

    async def handle(request: Request) -> Response:
        if request.method == "GET" and request.url.path.endswith("/rules"):
            return Response(200, json=[])
        if request.method == "POST" and request.url.path.endswith("/rules"):
            return Response(201, json={"id": "created-rule"})
        if request.method == "DELETE":
            deleted.append(request.url.path.rsplit("/", 1)[-1])
            return Response(204)
        return Response(404)

    async with AsyncClient(transport=MockTransport(handle), base_url="http://test") as client:
        async with installed_rule(
            client,
            datasource_key="column_policy_eval",
            tenant_id="tenant-id",
            name="eval-mask-email",
            rule_doc={
                "select": {"kind": "column_pattern", "pattern": "email"},
                "action": {"kind": "deny"},
            },
        ) as rule_id:
            assert rule_id == "created-rule"
        assert deleted == ["created-rule"]


async def test_eval_source_lock_commits_before_yield_and_unlocks_after_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _FakeConnection()
    monkeypatch.setattr(runner, "get_engine", lambda: _FakeEngine(connection))

    with pytest.raises(RuntimeError, match="simulated eval failure"):
        async with runner.fixture_source_lock("column_policy_eval", "tenant-a"):
            assert connection.commits == 1
            assert not connection.in_transaction()
            raise RuntimeError("simulated eval failure")

    assert connection.commits == 2
    assert not connection.in_transaction()
    assert "pg_advisory_lock(" in connection.statements[0]
    assert "pg_advisory_unlock(" in connection.statements[1]
    assert not connection.invalidated


async def test_tag_fixture_cleans_only_the_new_tag() -> None:
    deleted: list[str] = []
    tag_row = {
        "id": "created-tag",
        "schema_name": "tenant_eval",
        "table_name": "records",
        "column_name": "email",
        "tags": ["eval-pii"],
    }
    tag_reads = 0

    async def handle(request: Request) -> Response:
        nonlocal tag_reads
        if request.method == "GET" and request.url.path.endswith("/tags"):
            tag_reads += 1
            return Response(200, json=[] if tag_reads == 1 else [tag_row])
        if request.method == "PUT" and request.url.path.endswith("/tags"):
            return Response(204)
        if request.method == "DELETE":
            deleted.append(request.url.path.rsplit("/", 1)[-1])
            return Response(204)
        return Response(404)

    async with (
        AsyncClient(transport=MockTransport(handle), base_url="http://test") as client,
        installed_tags(
            client,
            datasource_key="column_policy_eval",
            tenant_id="tenant-id",
            tag={
                "schema_name": "tenant_eval",
                "table_name": "records",
                "column_name": "email",
                "tags": ["eval-pii"],
            },
        ),
    ):
        pass
    assert deleted == ["created-tag"]


async def test_failed_rule_install_does_not_delete_existing_rules() -> None:
    deleted: list[str] = []

    async def handle(request: Request) -> Response:
        if request.method == "GET" and request.url.path.endswith("/rules"):
            return Response(200, json=[{"id": "preexisting", "name": "other"}])
        if request.method == "POST" and request.url.path.endswith("/rules"):
            return Response(400, json={"detail": "invalid"})
        if request.method == "DELETE":
            deleted.append(request.url.path.rsplit("/", 1)[-1])
            return Response(204)
        return Response(404)

    async with AsyncClient(transport=MockTransport(handle), base_url="http://test") as client:
        with pytest.raises(RuntimeError, match="invalid"):
            async with installed_rule(
                client,
                datasource_key="column_policy_eval",
                tenant_id="tenant-id",
                name="eval-bad-rule",
                rule_doc={"bad": True},
            ):
                pytest.fail("invalid rule unexpectedly installed")
    assert deleted == []


def test_dedicated_eval_source_must_be_named() -> None:
    with pytest.raises(ValueError, match="独立数据源"):
        ensure_dedicated_datasource("")

    assert ensure_dedicated_datasource("column_policy_eval") == "column_policy_eval"

"""审计查询全栈测试。

SQL 审计/操作日志分页筛选+倒序+详情完整 sql_text;行级可见性(非 ALL
强制本人,传值被覆盖;详情 403 同形);无权限 403。真实 PG。
"""
# pyright: reportPrivateUsage=false

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import MakeUser
from tests.test_chat_query import _auth, _bind, _default_tenant_id, _login, _mk_role_with_perms
from tests.test_rag_admin import _admin_token


def test_sql_interpret_advisory_engine_contracts_with_and_without_catalog() -> None:
    import liannu

    engine = liannu.Engine("postgres")
    policy = liannu.Policy({}, dialect="postgres")
    passed = engine.interpret("SELECT 1", policy)
    blocked = engine.interpret("DROP TABLE users", policy)
    assert passed["contract_version"] == "interpretation/1"
    assert passed["verdict"] == "PASS"
    assert blocked["contract_version"] == "interpretation/1"
    assert blocked["verdict"] == "BLOCKED"

    catalog: dict[str, Any] = {
        "version": 1,
        "dialect": "postgres",
        "case_sensitive": False,
        "default_schema": "public",
        "search_path": ["public"],
        "schemas": [
            {
                "name": "public",
                "complete": True,
                "tables": [
                    {
                        "name": "users",
                        "complete": True,
                        "columns": [{"name": "id", "type": "uuid", "nullable": False, "tags": []}],
                        "primary_key": ["id"],
                        "foreign_keys": [],
                    }
                ],
            }
        ],
    }
    no_catalog = engine.advisory("SELECT * FROM users", policy)
    with_catalog = engine.advisory("SELECT * FROM users", policy, catalog)
    assert no_catalog["contract_version"] == "advisory/1"
    assert any(item.get("missing") == "catalog" for item in no_catalog["skipped_rules"])
    assert with_catalog["contract_version"] == "advisory/1"
    assert with_catalog["skipped_rules"] == []
    assert with_catalog["advisories"]
    assert all({"rule", "level", "message"} <= item.keys() for item in with_catalog["advisories"])


def _workload_input(*, threshold_unit: str | None = "ms") -> dict[str, object]:
    policy: dict[str, object] = {
        "ranking": {
            "metric_id": "duration.execution",
            "statistic": "sum",
            "unit": "ms",
            "temporality": "single",
        }
    }
    if threshold_unit is not None:
        policy["thresholds"] = [
            {
                "metric_id": "duration.execution",
                "statistic": "sample",
                "temporality": "single",
                "unit": threshold_unit,
                "op": ">",
                "value": {"coefficient": 1000, "scale": 0},
            }
        ]
    return {
        "dialect": "postgres",
        "observations": [
            {
                "kind": "execution_sample",
                "identity": {
                    "namespace": "kongming.audit",
                    "scope": {"datasource_key": "default"},
                    "native_id": "audit-row-1",
                },
                "sql": "SELECT private_column FROM private_table",
                "metrics": [
                    {
                        "metric_id": "duration.execution",
                        "value": {"coefficient": 1200, "scale": 0},
                        "unit": "ms",
                        "statistic": "sample",
                        "temporality": "single",
                        "source_field": "sys_sql_audit.duration_ms",
                    }
                ],
            }
        ],
        "policy": policy,
    }


def test_workload_engine_contract_versions_thresholds_and_sql_privacy() -> None:
    import liannu

    engine = liannu.Engine("postgres")
    threshold_hit = engine.workload(_workload_input())
    assert threshold_hit["contract_version"] == "workload-analysis/1"
    assert threshold_hit["status"] == "BLOCKED"
    serialized = json.dumps(threshold_hit)
    assert "SELECT private_column FROM private_table" not in serialized
    assert threshold_hit == engine.workload(_workload_input())

    no_threshold = engine.workload(_workload_input(threshold_unit=None))
    assert no_threshold["status"] == "PASS"
    assert no_threshold["findings"] == []

    incompatible_unit = engine.workload(_workload_input(threshold_unit="s"))
    assert incompatible_unit["status"] == "ERROR"
    assert incompatible_unit["skipped"][0]["reason"] == "WORKLOAD_UNIT_INCOMPATIBLE"


def test_workload_payload_limit_rejects_full_sample_batch() -> None:
    from kongming.audit.ports import AuditRepo
    from kongming.audit.workload import (
        WorkloadAnalysisService,
        WorkloadPayloadLimitExceeded,
        WorkloadRequest,
    )

    now = datetime.now(UTC)
    request = WorkloadRequest(
        tenant_id=None,
        datasource_key="default",
        start_time=now - timedelta(minutes=1),
        end_time=now,
        threshold_ms=None,
        ranking="sum",
    )
    rows: list[dict[str, object]] = [
        {
            "id": "audit-row-1",
            "tenant_id": str(uuid.uuid4()),
            "sql_text": "x" * (16 * 1024 * 1024),
            "duration_ms": 1,
        }
    ]
    service = WorkloadAnalysisService(cast(AuditRepo, object()))
    with pytest.raises(WorkloadPayloadLimitExceeded, match="WORKLOAD_PAYLOAD_LIMIT_EXCEEDED"):
        service._payload(request, rows)


async def _mk_audit(
    s: AsyncSession,
    *,
    user_id: str | None,
    tenant_id: str,
    verdict: str = "PASS",
    block_reason: str | None = None,
    trace_id: str | None = None,
    question: str = "问句",
    created_at: datetime | None = None,
) -> str:
    aid = (
        await s.execute(
            text(
                "INSERT INTO public.sys_sql_audit"
                " (id, trace_id, user_id, tenant_id, datasource_key, question,"
                "  sql_text, verdict, block_reason, row_count, duration_ms, created_at)"
                " VALUES (gen_random_uuid(), :tr, :u, :t, 'default', :q,"
                "  'SELECT count(*) FROM goods', :v, :br, 4, 12, :ca) RETURNING id"
            ),
            {
                "tr": trace_id or uuid.uuid4().hex[:16],
                "u": user_id,
                "t": tenant_id,
                "q": question,
                "v": verdict,
                "br": block_reason,
                "ca": created_at or datetime.now(UTC),
            },
        )
    ).scalar_one()
    await s.commit()
    return str(aid)


async def _mk_oper(
    s: AsyncSession, *, user_id: str | None, action: str = "user.create", ip: str | None = None
) -> None:
    await s.execute(
        text(
            "INSERT INTO public.sys_oper_log (id, user_id, action, target, detail, ip)"
            " VALUES (gen_random_uuid(), :u, :a, 'target', '{}', :ip)"
        ),
        {"u": user_id, "a": action, "ip": ip},
    )
    await s.commit()


async def _self_audit_user(
    client: AsyncClient, s: AsyncSession, make_user: MakeUser, username: str
) -> tuple[str, str]:
    """SELF 数据范围 + system:audit:view(测非 ALL 行级可见性)。"""
    from kongming.auth.seed import seed_all
    from kongming.config import get_settings

    await seed_all(s, get_settings())
    uid = await make_user(username)
    rid = await _mk_role_with_perms(s, f"AUD-{username}", ["system:audit:view"])
    await _bind(s, "sys_user_role", uid, rid)
    await _bind(s, "sys_user_tenant", uid, await _default_tenant_id(s))
    return uid, _login(uid)


# ============ SQL 审计分页/详情 ============


async def test_sql_page_filters_and_order(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    token = await _admin_token(client, session)
    tid = await _default_tenant_id(session)
    now = datetime.now(UTC)
    a1 = await _mk_audit(
        session,
        user_id=None,
        tenant_id=tid,
        verdict="PASS",
        trace_id="trace-aaa",
        created_at=now - timedelta(hours=2),
    )
    a2 = await _mk_audit(
        session,
        user_id=None,
        tenant_id=tid,
        verdict="BLOCKED",
        trace_id="trace-bbb",
        created_at=now - timedelta(hours=1),
    )
    r = await client.get("/audit/sql/page", headers=_auth(token))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert [i["id"] for i in body["items"]] == [a2, a1]  # created_at 倒序
    assert body["items"][0]["tenant_key"] == "default"
    # verdict 筛选
    r = await client.get("/audit/sql/page", params={"verdict": "BLOCKED"}, headers=_auth(token))
    assert [i["id"] for i in r.json()["items"]] == [a2]
    # trace_id 筛选
    r = await client.get("/audit/sql/page", params={"trace_id": "trace-aaa"}, headers=_auth(token))
    assert [i["id"] for i in r.json()["items"]] == [a1]
    # 时间范围(起:1.5 小时前——只有 a2)
    r = await client.get(
        "/audit/sql/page",
        params={"start_time": (now - timedelta(hours=1, minutes=30)).isoformat()},
        headers=_auth(token),
    )
    assert [i["id"] for i in r.json()["items"]] == [a2]


async def test_sql_detail_full_text(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    token = await _admin_token(client, session)
    tid = await _default_tenant_id(session)
    aid = await _mk_audit(session, user_id=None, tenant_id=tid)
    r = await client.get(f"/audit/sql/{aid}", headers=_auth(token))
    assert r.status_code == 200
    body = r.json()
    assert body["sql_text"] == "SELECT count(*) FROM goods"  # 完整非截断
    assert body["verdict"] == "PASS"
    # 不存在 403 同形(不区分不存在与无权)
    r = await client.get(f"/audit/sql/{uuid.uuid4()}", headers=_auth(token))
    assert r.status_code == 403


async def test_sql_understanding_routes_pass_through_reports(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kongming.audit import router as audit_router

    catalog: dict[str, Any] = {
        "version": 1,
        "dialect": "postgres",
        "case_sensitive": False,
        "default_schema": None,
        "search_path": [],
        "schemas": [],
    }
    catalog_calls = 0

    async def available_catalog(_session: AsyncSession, _row: dict[str, object]) -> dict[str, Any]:
        nonlocal catalog_calls
        catalog_calls += 1
        return catalog

    monkeypatch.setattr(audit_router, "_understanding_catalog", available_catalog)
    token = await _admin_token(client, session)
    tid = await _default_tenant_id(session)
    aid = await _mk_audit(session, user_id=None, tenant_id=tid, question="", verdict="PASS")
    await session.execute(
        text("UPDATE public.sys_sql_audit SET sql_text='SELECT 1' WHERE id=CAST(:id AS uuid)"),
        {"id": aid},
    )
    await session.commit()
    interpreted = await client.get(f"/audit/sql/{aid}/interpretation", headers=_auth(token))
    reviewed = await client.get(f"/audit/sql/{aid}/advisory", headers=_auth(token))
    assert interpreted.status_code == 200, interpreted.text
    assert interpreted.json()["contract_version"] == "interpretation/1"
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["contract_version"] == "advisory/1"
    assert catalog_calls == 2


async def test_sql_interpretation_keeps_column_block_code_in_audit_record(
    client: AsyncClient, session: AsyncSession
) -> None:
    token = await _admin_token(client, session)
    tenant_id = await _default_tenant_id(session)
    audit_id = await _mk_audit(
        session,
        user_id=None,
        tenant_id=tenant_id,
        verdict="BLOCKED",
        block_reason=json.dumps({"code": "COLUMN_DENIED", "reason": "COLUMN_DENIED: email"}),
    )
    await session.execute(
        text("UPDATE public.sys_sql_audit SET sql_text='SELECT 1' WHERE id=CAST(:id AS uuid)"),
        {"id": audit_id},
    )
    await session.commit()
    detail = await client.get(f"/audit/sql/{audit_id}", headers=_auth(token))
    response = await client.get(f"/audit/sql/{audit_id}/interpretation", headers=_auth(token))
    assert detail.status_code == 200, detail.text
    assert detail.json()["verdict"] == "BLOCKED"
    assert "COLUMN_DENIED" in detail.json()["block_reason"]
    assert response.status_code == 200, response.text
    assert response.json()["verdict"] == "PASS"


async def test_workload_index_matches_sample_query(session: AsyncSession) -> None:
    index_def = await session.scalar(
        text(
            "SELECT indexdef FROM pg_indexes WHERE schemaname='public' "
            "AND tablename='sys_sql_audit' "
            "AND indexname='idx_sql_audit_workload_source_time'"
        )
    )
    assert index_def is not None
    assert "(datasource_key, created_at, id)" in str(index_def)
    assert "INCLUDE (tenant_id, duration_ms)" in str(index_def)
    assert "'PASS'::text" in str(index_def)
    assert "duration_ms IS NOT NULL" in str(index_def)


async def test_workload_payload_metadata_rejects_before_loading_sql() -> None:
    from kongming.audit.ports import AuditRepo
    from kongming.audit.workload import (
        WorkloadAnalysisService,
        WorkloadPayloadLimitExceeded,
        WorkloadRequest,
    )

    class _Repo:
        async def user_has_scope_all(self, *, user_id: str) -> bool:
            return True

        async def workload_sample_metadata(self, **_kwargs: object) -> list[dict[str, object]]:
            return [
                {
                    "id": uuid.uuid4(),
                    "tenant_id": uuid.uuid4(),
                    "duration_ms": 1,
                    "sql_json_bytes": 16 * 1024 * 1024 + 3,
                }
            ]

        async def workload_samples(self, **_kwargs: object) -> list[dict[str, object]]:
            raise AssertionError("超限后不能读取 SQL 原文")

    now = datetime.now(UTC)
    request = WorkloadRequest(
        tenant_id=None,
        datasource_key="default",
        start_time=now - timedelta(minutes=1),
        end_time=now,
        threshold_ms=None,
        ranking="sum",
    )

    class _Engine:
        def workload(self, payload: dict[str, Any]) -> dict[str, Any]:
            raise AssertionError("超限后不能调用分析器")

    service = WorkloadAnalysisService(cast(AuditRepo, _Repo()))
    with pytest.raises(WorkloadPayloadLimitExceeded, match="WORKLOAD_PAYLOAD_LIMIT_EXCEEDED"):
        await service.analyze(actor_id="user-id", request=request, engine=_Engine())


async def test_workload_rejects_sample_deleted_between_metadata_and_sql_read() -> None:
    from kongming.audit.ports import AuditRepo
    from kongming.audit.workload import (
        WorkloadAnalysisService,
        WorkloadRequest,
        WorkloadSampleChanged,
    )

    selected_id = uuid.uuid4()

    class _Repo:
        async def user_has_scope_all(self, *, user_id: str) -> bool:
            return True

        async def workload_sample_metadata(self, **_kwargs: object) -> list[dict[str, object]]:
            return [
                {
                    "id": selected_id,
                    "tenant_id": uuid.uuid4(),
                    "duration_ms": 1,
                    "sql_json_bytes": 10,
                }
            ]

        async def workload_samples(self, **_kwargs: object) -> list[dict[str, object]]:
            return []

    now = datetime.now(UTC)
    request = WorkloadRequest(
        tenant_id=None,
        datasource_key="default",
        start_time=now - timedelta(minutes=1),
        end_time=now,
        threshold_ms=None,
        ranking="sum",
    )

    class _Engine:
        def workload(self, payload: dict[str, Any]) -> dict[str, Any]:
            raise AssertionError("样本变化后不能调用分析器")

    service = WorkloadAnalysisService(cast(AuditRepo, _Repo()))
    with pytest.raises(WorkloadSampleChanged, match="WORKLOAD_SAMPLE_CHANGED"):
        await service.analyze(actor_id="user-id", request=request, engine=_Engine())


async def test_workload_sql_json_size_matches_python_payload_encoding(
    session: AsyncSession,
) -> None:
    for value in ("a'\\b\n", "你好😀", 'quote " slash /'):
        sql_bytes = await session.scalar(
            text("SELECT octet_length(to_json(CAST(:value AS text))::text)"),
            {"value": value},
        )
        payload_bytes = len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())
        assert sql_bytes == payload_bytes


async def test_workload_analysis_uses_pass_audit_samples(
    client: AsyncClient, session: AsyncSession
) -> None:
    token = await _admin_token(client, session)
    tenant_id = await _default_tenant_id(session)
    now = datetime.now(UTC)
    pass_id = await _mk_audit(
        session, user_id=None, tenant_id=tenant_id, verdict="PASS", created_at=now
    )
    await _mk_audit(session, user_id=None, tenant_id=tenant_id, verdict="BLOCKED", created_at=now)
    response = await client.post(
        "/audit/workload",
        headers=_auth(token),
        json={
            "datasource_key": "default",
            "start_time": (now - timedelta(minutes=1)).isoformat(),
            "end_time": (now + timedelta(minutes=1)).isoformat(),
            "threshold_ms": 10,
            "ranking": "sum",
        },
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["contract_version"] == "workload-analysis/1"
    assert report["record_count"] == 1
    assert report["status"] == "BLOCKED"
    assert report["groups"][0]["identity"]["native_id"] == pass_id
    assert "SELECT count(*) FROM goods" not in response.text


async def test_workload_analysis_constrains_non_all_user_to_bound_tenants(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    user_id, token = await _self_audit_user(client, session, make_user, "audit-workload-self")
    visible_tenant_id = await _default_tenant_id(session)
    hidden_tenant_id = str(
        (
            await session.execute(
                text(
                    "INSERT INTO public.sys_tenant"
                    " (id, tenant_key, tenant_name, status)"
                    " VALUES (gen_random_uuid(), 'audit-workload-hidden',"
                    " 'audit-workload-hidden', 'ACTIVE') RETURNING id"
                )
            )
        ).scalar_one()
    )
    await session.commit()
    disabled_tenant_id = str(
        (
            await session.execute(
                text(
                    "INSERT INTO public.sys_tenant"
                    " (id, tenant_key, tenant_name, status)"
                    " VALUES (gen_random_uuid(), 'audit-workload-disabled',"
                    " 'audit-workload-disabled', 'DISABLED') RETURNING id"
                )
            )
        ).scalar_one()
    )
    await _bind(session, "sys_user_tenant", user_id, disabled_tenant_id)
    now = datetime.now(UTC)
    visible_id = await _mk_audit(
        session, user_id=user_id, tenant_id=visible_tenant_id, verdict="PASS", created_at=now
    )
    await _mk_audit(
        session, user_id=None, tenant_id=hidden_tenant_id, verdict="PASS", created_at=now
    )
    disabled_id = await _mk_audit(
        session, user_id=None, tenant_id=disabled_tenant_id, verdict="PASS", created_at=now
    )
    response = await client.post(
        "/audit/workload",
        headers=_auth(token),
        json={
            "datasource_key": "default",
            "tenant_id": hidden_tenant_id,
            "start_time": (now - timedelta(minutes=1)).isoformat(),
            "end_time": (now + timedelta(minutes=1)).isoformat(),
            "ranking": "sum",
        },
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["record_count"] == 2
    assert {item["identity"]["native_id"] for item in report["groups"]} == {
        visible_id,
        disabled_id,
    }


async def test_sql_understanding_returns_stable_engine_error(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kongming.sqlfw import guard

    token = await _admin_token(client, session)
    tenant_id = await _default_tenant_id(session)
    audit_id = await _mk_audit(session, user_id=None, tenant_id=tenant_id)
    monkeypatch.setattr(guard, "_load_engine", lambda: None)
    for resource in ("interpretation", "advisory"):
        response = await client.get(f"/audit/sql/{audit_id}/{resource}", headers=_auth(token))
        assert response.status_code == 503
        assert response.json()["detail"] == "LIANNU_ENGINE_UNAVAILABLE"


async def test_workload_analysis_rejects_over_limit_batch(
    client: AsyncClient, session: AsyncSession
) -> None:
    token = await _admin_token(client, session)
    tenant_id = await _default_tenant_id(session)
    now = datetime.now(UTC)
    await session.execute(
        text(
            "INSERT INTO public.sys_sql_audit"
            " (id, trace_id, tenant_id, datasource_key, sql_text, verdict, duration_ms, created_at)"
            " SELECT gen_random_uuid(), 'load-' || n, CAST(:tenant AS uuid), 'default',"
            " 'SELECT 1', 'PASS', 1, :created FROM generate_series(1, 1001) n"
        ),
        {"tenant": tenant_id, "created": now},
    )
    await session.commit()
    response = await client.post(
        "/audit/workload",
        headers=_auth(token),
        json={
            "datasource_key": "default",
            "start_time": (now - timedelta(minutes=1)).isoformat(),
            "end_time": (now + timedelta(minutes=1)).isoformat(),
            "ranking": "sum",
        },
    )
    assert response.status_code == 413
    assert response.json()["detail"] == "WORKLOAD_SAMPLE_LIMIT_EXCEEDED"


async def test_workload_analysis_rejects_invalid_window(
    client: AsyncClient, session: AsyncSession
) -> None:
    token = await _admin_token(client, session)
    now = datetime.now(UTC)
    response = await client.post(
        "/audit/workload",
        headers=_auth(token),
        json={
            "datasource_key": "default",
            "start_time": now.isoformat(),
            "end_time": now.isoformat(),
            "ranking": "sum",
        },
    )
    assert response.status_code == 422


async def test_sql_understanding_respects_audit_visibility(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    _uid, token = await _self_audit_user(client, session, make_user, "aud-understanding")
    aid = await _mk_audit(
        session,
        user_id=await make_user("aud-understanding-other"),
        tenant_id=await _default_tenant_id(session),
    )
    for resource in ("interpretation", "advisory"):
        response = await client.get(f"/audit/sql/{aid}/{resource}", headers=_auth(token))
        assert response.status_code == 403


async def test_sql_visibility_self_forced(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    uid_self, token_self = await _self_audit_user(client, session, make_user, "aud-self")
    tid = await _default_tenant_id(session)
    uid_other = await make_user("aud-other")
    aid_own = await _mk_audit(session, user_id=uid_self, tenant_id=tid)
    aid_other = await _mk_audit(session, user_id=uid_other, tenant_id=tid)
    # 分页:强制本人
    r = await client.get("/audit/sql/page", headers=_auth(token_self))
    assert [i["id"] for i in r.json()["items"]] == [aid_own]
    # 显式传 user_id=他人:被覆盖仍只见本人
    r = await client.get(
        "/audit/sql/page", params={"user_id": uid_other}, headers=_auth(token_self)
    )
    assert [i["id"] for i in r.json()["items"]] == [aid_own]
    # 详情:本人可见;他人 403 同形
    r = await client.get(f"/audit/sql/{aid_own}", headers=_auth(token_self))
    assert r.status_code == 200
    r = await client.get(f"/audit/sql/{aid_other}", headers=_auth(token_self))
    assert r.status_code == 403
    # 超管传 user_id 生效
    token_admin = await _admin_token(client, session)
    r = await client.get(
        "/audit/sql/page", params={"user_id": uid_other}, headers=_auth(token_admin)
    )
    assert [i["id"] for i in r.json()["items"]] == [aid_other]


async def test_sql_page_no_perm_403(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    from tests.test_chat_query import _user_with_chat_perm

    _, token = await _user_with_chat_perm(session, make_user, "aud-np")
    r = await client.get("/audit/sql/page", headers=_auth(token))
    assert r.status_code == 403


# ============ 操作日志分页 ============


async def test_oper_page_filters_and_visibility(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    token = await _admin_token(client, session)
    uid_self, token_self = await _self_audit_user(client, session, make_user, "audop-self")
    await _mk_oper(session, user_id=uid_self, action="user.create", ip="10.0.0.1")
    await _mk_oper(session, user_id=None, action="rag.reindex")
    # 超管全量+action 筛选
    r = await client.get("/audit/oper/page", headers=_auth(token))
    assert r.status_code == 200
    assert r.json()["total"] == 2
    r = await client.get("/audit/oper/page", params={"action": "user.create"}, headers=_auth(token))
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["ip"] == "10.0.0.1"  # ip 列透出
    assert items[0]["user_nickname"] is not None
    # 非 ALL 强制本人(user_id=None 的系统调用不可见——vis 强制 user_id=本人)
    r = await client.get("/audit/oper/page", headers=_auth(token_self))
    assert [i["action"] for i in r.json()["items"]] == ["user.create"]


async def test_oper_page_no_perm_403(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    from tests.test_chat_query import _user_with_chat_perm

    _, token = await _user_with_chat_perm(session, make_user, "audop-np")
    r = await client.get("/audit/oper/page", headers=_auth(token))
    assert r.status_code == 403


# ============ 请求 IP 与操作日志 ============


async def test_oper_log_ip_recorded_from_request(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    """管理写请求的操作日志记录 contextvar 中的客户端 IP。"""
    token = await _admin_token(client, session)
    r = await client.post(
        "/system/roles",
        json={"role_key": "IP_PROBE", "role_name": "探针"},
        headers=_auth(token),
    )
    assert r.status_code in (200, 201, 204)
    ip = (
        await session.execute(
            text(
                "SELECT ip FROM public.sys_oper_log WHERE action='role.create'"
                " ORDER BY created_at DESC LIMIT 1"
            )
        )
    ).scalar_one()
    assert ip == "127.0.0.1"  # httpx ASGITransport 默认 client host


async def test_oper_log_ip_none_without_request_context(
    session: AsyncSession,
) -> None:
    """无请求上下文(后台任务/直调):ip=None 不炸,语义正确(非用户请求无 ip)。"""
    from kongming.auth.repository import SqlOperLogRepo

    await SqlOperLogRepo(session).add(None, "test.direct", None, {})
    await session.commit()
    ip = (
        await session.execute(
            text(
                "SELECT ip FROM public.sys_oper_log WHERE action='test.direct'"
                " ORDER BY created_at DESC LIMIT 1"
            )
        )
    ).scalar_one()
    assert ip is None


# ============ 敏感参数脱敏锁定(audit spec) ============

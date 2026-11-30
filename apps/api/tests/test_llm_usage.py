"""llmusage 端点测试(multi-model-routing spec):
落库/反解/聚合/守门;采集补全(latency/status)/趋势/明细/时间线。"""
# pyright: reportPrivateUsage=false

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.seed import seed_all
from kongming.config import get_settings
from tests.conftest import MakeUser
from tests.test_toolcall import _bind, _login

INTERNAL = {"X-Internal-Token": "test-internal-token"}


async def _admin_token(  # pyright: ignore[reportUnusedFunction]
    client: AsyncClient, s: AsyncSession
) -> str:
    await seed_all(s, get_settings())
    return _login(get_settings().admin_subject)


def _records(tenant_key: str | None = "default") -> dict[str, Any]:
    return {
        "records": [
            {
                "trace_id": "tr-u1",
                "tenant_key": tenant_key,
                "model": "qwen-plus",
                "task": "SQL_GEN",
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "total_tokens": 150,
            },
            {
                "trace_id": "tr-u1",
                "tenant_key": tenant_key,
                "model": "qwen-plus",
                "task": "SUMMARIZE",
                "prompt_tokens": 200,
                "completion_tokens": 60,
                "total_tokens": 260,
            },
        ]
    }


async def test_internal_token_required(client: AsyncClient) -> None:
    r = await client.post("/internal/llm-usage", json=_records())
    assert r.status_code == 403


async def test_report_persists_and_resolves_tenant(
    client: AsyncClient, session: AsyncSession
) -> None:
    await seed_all(session, get_settings())
    r = await client.post("/internal/llm-usage", headers=INTERNAL, json=_records())
    assert r.status_code == 200
    assert r.json()["accepted"] == 2
    rows = (
        await session.execute(
            text(
                "SELECT tenant_id, model, task, total_tokens FROM public.sys_llm_usage"
                " ORDER BY task"
            )
        )
    ).all()
    assert len(rows) == 2
    default_tid = (
        await session.execute(text("SELECT id FROM public.sys_tenant WHERE tenant_key='default'"))
    ).scalar_one()
    assert all(str(r.tenant_id) == str(default_tid) for r in rows)
    assert {r.task for r in rows} == {"SQL_GEN", "SUMMARIZE"}


async def test_report_unknown_tenant_null(client: AsyncClient, session: AsyncSession) -> None:
    await seed_all(session, get_settings())
    r = await client.post(
        "/internal/llm-usage", headers=INTERNAL, json=_records(tenant_key="ghost")
    )
    assert r.status_code == 200
    n = (
        await session.execute(
            text("SELECT count(*) FROM public.sys_llm_usage WHERE tenant_id IS NULL")
        )
    ).scalar_one()
    assert n == 2


async def test_report_validation_422(client: AsyncClient) -> None:
    r = await client.post(
        "/internal/llm-usage",
        headers=INTERNAL,
        json={"records": [{"model": "", "task": "X"}]},
    )
    assert r.status_code == 422
    r2 = await client.post("/internal/llm-usage", headers=INTERNAL, json={"records": []})
    assert r2.status_code == 422


async def test_summary_aggregates(client: AsyncClient, session: AsyncSession) -> None:
    await seed_all(session, get_settings())
    await client.post("/internal/llm-usage", headers=INTERNAL, json=_records())
    token = _login(client)
    r = await client.get("/system/llm-usage/summary", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 2
    by_task = {i["task"]: i for i in items}
    assert by_task["SQL_GEN"]["calls"] == 1
    assert by_task["SQL_GEN"]["total_tokens"] == 150
    assert by_task["SUMMARIZE"]["total_tokens"] == 260
    assert all(i["tenant_key"] == "default" for i in items)


async def test_summary_forbidden(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    await seed_all(session, get_settings())
    uid = await make_user("usage_plain")
    tid = (
        await session.execute(text("SELECT id FROM public.sys_tenant WHERE tenant_key='default'"))
    ).scalar_one()
    await _bind(session, "sys_user_tenant", uid, str(tid))
    token = _login(client)
    r = await client.get("/system/llm-usage/summary", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403


# ========== agent-observability ==========


async def _seed_usage_rows(s: AsyncSession, rows: list[dict[str, Any]]) -> None:
    for r in rows:
        await s.execute(
            text(
                "INSERT INTO public.sys_llm_usage"
                " (id, trace_id, tenant_id, model, task, prompt_tokens,"
                "  completion_tokens, total_tokens, latency_ms, status, created_at)"
                " VALUES (gen_random_uuid(), :tr, NULL, :m, :task, :pt, :ct, :tt,"
                "         :lat, :st, :ca)"
            ),
            r,
        )
    await s.commit()


async def test_report_persists_latency_status(client: AsyncClient, session: AsyncSession) -> None:
    """上报含 latency_ms/status 落库(失败调用也上报,usage=0)。"""
    await seed_all(session, get_settings())
    payload = {
        "records": [
            {
                "trace_id": "tr-038a",
                "tenant_key": "default",
                "model": "qwen-plus",
                "task": "SQL_GEN",
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "latency_ms": 30001,
                "status": "ERROR",
            }
        ]
    }
    r = await client.post("/internal/llm-usage", headers=INTERNAL, json=payload)
    assert r.status_code == 200
    row = (
        await session.execute(
            text("SELECT latency_ms, status FROM public.sys_llm_usage WHERE trace_id='tr-038a'")
        )
    ).one()
    assert row.latency_ms == 30001
    assert row.status == "ERROR"


async def test_report_backcompat_defaults(client: AsyncClient, session: AsyncSession) -> None:
    """旧 agent 上报(无新字段)缺省 SUCCESS/NULL latency,兼容窗口。"""
    await seed_all(session, get_settings())
    r = await client.post("/internal/llm-usage", headers=INTERNAL, json=_records())
    assert r.status_code == 200
    rows = (
        await session.execute(
            text("SELECT status, latency_ms FROM public.sys_llm_usage WHERE trace_id='tr-u1'")
        )
    ).all()
    assert len(rows) == 2
    assert all(r.status == "SUCCESS" and r.latency_ms is None for r in rows)


async def test_summary_error_and_latency_stats(client: AsyncClient, session: AsyncSession) -> None:
    """calls_error 计数;延迟统计仅 SUCCESS 参与(ERROR 的 30001 不入)。"""
    await seed_all(session, get_settings())
    await _seed_usage_rows(
        session,
        [
            {
                "tr": "tr-038b",
                "m": "qwen-plus",
                "task": "SQL_GEN",
                "pt": 10,
                "ct": 5,
                "tt": 15,
                "lat": 100,
                "st": "SUCCESS",
                "ca": datetime.now(UTC),
            },
            {
                "tr": "tr-038b",
                "m": "qwen-plus",
                "task": "SQL_GEN",
                "pt": 10,
                "ct": 5,
                "tt": 15,
                "lat": 300,
                "st": "SUCCESS",
                "ca": datetime.now(UTC),
            },
            {
                "tr": "tr-038b",
                "m": "qwen-plus",
                "task": "SQL_GEN",
                "pt": 0,
                "ct": 0,
                "tt": 0,
                "lat": 30001,
                "st": "ERROR",
                "ca": datetime.now(UTC),
            },
        ],
    )
    token = _login(client)
    r = await client.get("/system/llm-usage/summary", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    item = next(i for i in r.json()["items"] if i["task"] == "SQL_GEN")
    assert item["calls"] == 3
    assert item["calls_error"] == 1
    assert item["latency_ms_avg"] == 200  # (100+300)/2
    assert item["latency_ms_max"] == 300


async def test_trend_pads_zero_days(client: AsyncClient, session: AsyncSession) -> None:
    """趋势逐天补零(桶数=days;今天桶含刚落记录)。"""
    await seed_all(session, get_settings())
    await _seed_usage_rows(
        session,
        [
            {
                "tr": "tr-038c",
                "m": "qwen-plus",
                "task": "CHAT",
                "pt": 1,
                "ct": 1,
                "tt": 2,
                "lat": 50,
                "st": "SUCCESS",
                "ca": datetime.now(UTC),
            },
        ],
    )
    token = _login(client)
    r = await client.get(
        "/system/llm-usage/trend",
        params={"days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    points = r.json()["points"]
    assert len(points) == 7
    assert sum(p["calls"] for p in points) == 1
    assert sum(p["calls_error"] for p in points) == 0
    assert sum(p["total_tokens"] for p in points) == 2
    assert all(p["calls"] == 0 for p in points[:-1])


async def test_trend_days_bounds(client: AsyncClient, session: AsyncSession) -> None:
    await seed_all(session, get_settings())
    token = _login(client)
    r = await client.get(
        "/system/llm-usage/trend",
        params={"days": 91},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 422


async def test_page_filters_and_total(client: AsyncClient, session: AsyncSession) -> None:
    """明细分页——status/trace_id 筛选、倒序、total 一致。"""
    await seed_all(session, get_settings())
    base = {"m": "qwen-plus", "task": "SUMMARIZE", "pt": 1, "ct": 1, "tt": 2}
    await _seed_usage_rows(
        session,
        [
            {**base, "tr": "tr-038d", "lat": 10, "st": "SUCCESS", "ca": datetime.now(UTC)},
            {**base, "tr": "tr-038d", "lat": None, "st": "ERROR", "ca": datetime.now(UTC)},
            {
                **base | {"task": "SQL_GEN"},
                "tr": "tr-038e",
                "lat": 5,
                "st": "SUCCESS",
                "ca": datetime.now(UTC),
            },
        ],
    )
    token = _login(client)
    hdr = {"Authorization": f"Bearer {token}"}
    r = await client.get(
        "/system/llm-usage/page",
        params={"status": "ERROR"},
        headers=hdr,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["rows"][0]["status"] == "ERROR"
    assert body["rows"][0]["tenant_key"] == "unknown"
    r2 = await client.get(
        "/system/llm-usage/page",
        params={"trace_id": "tr-038d"},
        headers=hdr,
    )
    assert r2.json()["total"] == 2
    assert {row["status"] for row in r2.json()["rows"]} == {"SUCCESS", "ERROR"}
    r3 = await client.get(
        "/system/llm-usage/page",
        params={"task": "SQL_GEN", "model": "qwen-plus"},
        headers=hdr,
    )
    assert r3.json()["total"] == 1


async def test_timeline_merges_three_tables(client: AsyncClient, session: AsyncSession) -> None:
    """时间线按 trace 聚 LLM+TOOL+SQL 三路事件,时间升序。"""
    await seed_all(session, get_settings())
    tid = (
        await session.execute(text("SELECT id FROM public.sys_tenant WHERE tenant_key='default'"))
    ).scalar_one()
    admin_id = (
        await session.execute(text("SELECT id FROM public.sys_user WHERE username='admin'"))
    ).scalar_one()
    trace = uuid.uuid4().hex[:16]
    await _seed_usage_rows(
        session,
        [
            {
                "tr": trace,
                "m": "qwen-plus",
                "task": "REACT",
                "pt": 10,
                "ct": 5,
                "tt": 15,
                "lat": 800,
                "st": "SUCCESS",
                "ca": datetime.now(UTC),
            },
        ],
    )
    await session.execute(
        text(
            "INSERT INTO public.sys_tool_audit"
            " (id, trace_id, user_id, tenant_id, tool_name, status, duration_ms,"
            "  channel, created_at)"
            " VALUES (gen_random_uuid(), :tr, :u, :t, 'execute_sql', 'EXECUTED',"
            "         120, 'chat', :ca)"
        ),
        {"tr": trace, "u": admin_id, "t": tid, "ca": datetime.now(UTC)},
    )
    await session.execute(
        text(
            "INSERT INTO public.sys_sql_audit"
            " (id, trace_id, user_id, tenant_id, sql_text, verdict, duration_ms,"
            "  created_at)"
            " VALUES (gen_random_uuid(), :tr, :u, :t,"
            "         'SELECT 1', 'PASS', 40, :ca)"
        ),
        {"tr": trace, "u": admin_id, "t": tid, "ca": datetime.now(UTC)},
    )
    await session.commit()
    token = _login(client)
    r = await client.get(
        "/system/llm-usage/timeline",
        params={"trace_id": trace},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["trace_id"] == trace
    kinds = [e["kind"] for e in body["events"]]
    assert sorted(kinds) == ["LLM", "SQL", "TOOL"]
    ts_list = [e["ts"] for e in body["events"]]
    assert ts_list == sorted(ts_list)
    llm_ev = next(e for e in body["events"] if e["kind"] == "LLM")
    assert llm_ev["tokens"] == 15
    assert llm_ev["latency_ms"] == 800
    tool_ev = next(e for e in body["events"] if e["kind"] == "TOOL")
    assert tool_ev["name"] == "execute_sql"
    assert tool_ev["latency_ms"] == 120
    sql_ev = next(e for e in body["events"] if e["kind"] == "SQL")
    assert sql_ev["status"] == "PASS"
    assert sql_ev["name"] == "default"  # SQL 事件 name=数据源


async def test_timeline_empty_200(client: AsyncClient, session: AsyncSession) -> None:
    await seed_all(session, get_settings())
    token = _login(client)
    r = await client.get(
        "/system/llm-usage/timeline",
        params={"trace_id": "never-exists-038"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    assert r.json()["events"] == []


async def test_new_endpoints_forbidden(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    """trend/page/timeline 同挂 system:llm-usage:view。"""
    await seed_all(session, get_settings())
    uid = await make_user("usage_plain2")
    tid = (
        await session.execute(text("SELECT id FROM public.sys_tenant WHERE tenant_key='default'"))
    ).scalar_one()
    await _bind(session, "sys_user_tenant", uid, str(tid))
    token = _login(client)
    hdr = {"Authorization": f"Bearer {token}"}
    assert (await client.get("/system/llm-usage/trend", headers=hdr)).status_code == 403
    assert (await client.get("/system/llm-usage/page", headers=hdr)).status_code == 403
    assert (
        await client.get("/system/llm-usage/timeline", params={"trace_id": "x"}, headers=hdr)
    ).status_code == 403


# ========== 聚合/分页/趋势边界口径 ==========


async def test_summary_all_error_group_null_latency(
    client: AsyncClient, session: AsyncSession
) -> None:
    """纯 ERROR 组延迟统计 NULL 传播(全组无 SUCCESS latency 样本)。"""
    await seed_all(session, get_settings())
    await _seed_usage_rows(
        session,
        [
            {
                "tr": "tr-038f",
                "m": "qwen-plus",
                "task": "TITLER",
                "pt": 0,
                "ct": 0,
                "tt": 0,
                "lat": 5000,
                "st": "ERROR",
                "ca": datetime.now(UTC),
            },
            {
                "tr": "tr-038f",
                "m": "qwen-plus",
                "task": "TITLER",
                "pt": 0,
                "ct": 0,
                "tt": 0,
                "lat": 6000,
                "st": "ERROR",
                "ca": datetime.now(UTC),
            },
        ],
    )
    token = _login(client)
    r = await client.get("/system/llm-usage/summary", headers={"Authorization": f"Bearer {token}"})
    item = next(i for i in r.json()["items"] if i["task"] == "TITLER")
    assert item["calls"] == 2
    assert item["calls_error"] == 2
    assert item["latency_ms_avg"] is None  # ERROR 不入延迟统计
    assert item["latency_ms_max"] is None


async def test_bot_sink_persists_new_columns(client: AsyncClient, session: AsyncSession) -> None:
    """bot 请求内同步通道(insert_bot_usage_batch)
    落 latency_ms/status——收集器 ERROR 记录经 sink 可达落库。"""
    from kongming.llmusage.repository import SqlLlmUsageRepo

    await seed_all(session, get_settings())
    tid = (
        await session.execute(text("SELECT id FROM public.sys_tenant WHERE tenant_key='default'"))
    ).scalar_one()
    repo = SqlLlmUsageRepo(session)
    inserted = await repo.insert_bot_usage_batch(
        [
            {
                "trace_id": "tr-sink-038",
                "model": "qwen-plus",
                "task": "REACT",
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "seq": 0,
                "latency_ms": 1234,
                "status": "ERROR",
            }
        ],
        tenant_id=str(tid),
        bot_id=str(uuid.uuid4()),
    )
    assert len(inserted) == 1
    row = (
        await session.execute(
            text("SELECT latency_ms, status FROM public.sys_llm_usage WHERE trace_id='tr-sink-038'")
        )
    ).one()
    assert row.latency_ms == 1234
    assert row.status == "ERROR"


async def test_trend_cross_month_bucketing(client: AsyncClient, session: AsyncSession) -> None:
    """跨月窗口:上月日期行归上月桶,不溢进今天桶。"""
    await seed_all(session, get_settings())
    # 构造 35 天前±12h 的沪时日期(固定回退避开午夜边界;
    # 恒在 45 天窗口内且必非今天——按天号偏移的算式在每月
    # 1-6/29-31 号会落到窗外或当天)
    now_sh = datetime.now(UTC) + timedelta(hours=8)
    last_month = now_sh - timedelta(days=35, hours=12)
    await _seed_usage_rows(
        session,
        [
            {
                "tr": "tr-038g",
                "m": "qwen-plus",
                "task": "CHAT",
                "pt": 5,
                "ct": 5,
                "tt": 10,
                "lat": 30,
                "st": "SUCCESS",
                "ca": last_month - timedelta(hours=8),
            },  # 存回 UTC
        ],
    )
    token = _login(client)
    r = await client.get(
        "/system/llm-usage/trend",
        params={"days": 45},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    points = r.json()["points"]
    assert len(points) == 45
    assert sum(p["calls"] for p in points) == 1
    today = points[-1]["date"]
    bucket = next(p for p in points if p["calls"] == 1)
    assert bucket["date"] != today  # 归历史桶
    assert bucket["date"].endswith(last_month.strftime("-%m-%d"))


async def test_page_deep_offset_and_bounds(client: AsyncClient, session: AsyncSession) -> None:
    """深翻页越界空页 total 不变;days 上下界合法。"""
    await seed_all(session, get_settings())
    await _seed_usage_rows(
        session,
        [
            {
                "tr": "tr-038h",
                "m": "qwen-plus",
                "task": "CHAT",
                "pt": 1,
                "ct": 1,
                "tt": 2,
                "lat": 5,
                "st": "SUCCESS",
                "ca": datetime.now(UTC),
            },
        ],
    )
    token = _login(client)
    hdr = {"Authorization": f"Bearer {token}"}
    r = await client.get("/system/llm-usage/page", params={"page": 999}, headers=hdr)
    body = r.json()
    assert body["total"] >= 1
    assert body["rows"] == []
    for days in (1, 90):
        r_days = await client.get("/system/llm-usage/trend", params={"days": days}, headers=hdr)
        assert r_days.status_code == 200
        assert len(r_days.json()["points"]) == days


async def test_report_invalid_status_and_negative_latency_422(
    client: AsyncClient, session: AsyncSession
) -> None:
    """status 非法值 422;latency_ms 负值 422。"""
    await seed_all(session, get_settings())
    base = {
        "trace_id": "tr-x",
        "tenant_key": "default",
        "model": "qwen-plus",
        "task": "CHAT",
    }
    r = await client.post(
        "/internal/llm-usage",
        headers=INTERNAL,
        json={"records": [{**base, "status": "BOOM"}]},
    )
    assert r.status_code == 422
    r2 = await client.post(
        "/internal/llm-usage",
        headers=INTERNAL,
        json={"records": [{**base, "latency_ms": -1}]},
    )
    assert r2.status_code == 422


# ============ 出站协议归因 ============


def _records_protocol() -> dict[str, Any]:
    """两条同名 model、不同 protocol 的上报(混同拆分场景)。"""
    return {
        "records": [
            {
                "trace_id": "tr-p1",
                "tenant_key": "default",
                "model": "qwen-plus",
                "task": "SQL_GEN",
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
                "protocol": "openai",
            },
            {
                "trace_id": "tr-p1",
                "tenant_key": "default",
                "model": "qwen-plus",
                "task": "SQL_GEN",
                "prompt_tokens": 20,
                "completion_tokens": 5,
                "total_tokens": 25,
                "status": "ERROR",
                "protocol": "responses",
            },
        ]
    }


async def test_report_protocol_persisted(client: AsyncClient, session: AsyncSession) -> None:
    """agent→api 上报携带 protocol;三通道透传落库;未携带落 null 不报错。"""
    await seed_all(session, get_settings())
    r = await client.post("/internal/llm-usage", headers=INTERNAL, json=_records_protocol())
    assert r.status_code == 200
    rows = (
        await session.execute(
            text(
                "SELECT protocol, status FROM public.sys_llm_usage"
                " WHERE trace_id='tr-p1' ORDER BY total_tokens"
            )
        )
    ).all()
    assert [r.protocol for r in rows] == ["openai", "responses"]
    # 未携带 protocol 的旧版上报:落 null,不报错(滚动升级窗口)
    r2 = await client.post("/internal/llm-usage", headers=INTERNAL, json=_records())
    assert r2.status_code == 200
    n = (
        await session.execute(
            text("SELECT count(*) FROM public.sys_llm_usage WHERE protocol IS NULL")
        )
    ).scalar_one()
    assert n == 2


async def test_page_protocol_filter_and_column(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    """明细分页按 protocol 筛选只返回该协议行;同名 model 两条目
    流量可拆分;返回行含 protocol 列(null 行不炸)。"""
    await seed_all(session, get_settings())
    await client.post("/internal/llm-usage", headers=INTERNAL, json=_records_protocol())
    await client.post("/internal/llm-usage", headers=INTERNAL, json=_records())
    token = await _admin_token(client, session)
    r = await client.get(
        "/system/llm-usage/page?protocol=openai",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    protos = {row["protocol"] for row in r.json()["rows"]}
    assert protos == {"openai"}  # 只返回 openai 行(responses 行被过滤)
    r2 = await client.get(
        "/system/llm-usage/page?protocol=responses",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r2.status_code == 200
    assert all(row["protocol"] == "responses" for row in r2.json()["rows"])


async def test_summary_protocol_filter(
    client: AsyncClient, session: AsyncSession, make_user: MakeUser
) -> None:
    """汇总按 protocol 过滤后 tokens/calls 计数只含该协议;
    不过滤时与现状逐字一致;无权限 403。"""
    await seed_all(session, get_settings())
    await client.post("/internal/llm-usage", headers=INTERNAL, json=_records_protocol())
    token = await _admin_token(client, session)
    auth = {"Authorization": f"Bearer {token}"}
    unfiltered = await client.get("/system/llm-usage/summary", headers=auth)
    assert unfiltered.status_code == 200
    calls_all = sum(i["calls"] for i in unfiltered.json()["items"])
    filtered = await client.get("/system/llm-usage/summary?protocol=responses", headers=auth)
    assert filtered.status_code == 200
    calls_openai = sum(i["calls"] for i in filtered.json()["items"])
    assert calls_openai == 1  # responses 行仅 1 条(ERROR 行同样计入)
    assert calls_all == 2
    # 无 system:llm-usage:view → 403(既有守门,聚合零泄漏)
    uid = await make_user("usage_noperm_p")
    rid = await _mkdir_role(client, session, "USG-NOPERM-P", [])
    await _bind(session, "sys_user_role", uid, rid)
    await _bind(session, "sys_user_tenant", uid, await _default_tenant_id(session))
    token2 = _login(client)
    r403 = await client.get(
        "/system/llm-usage/summary?protocol=openai",
        headers={"Authorization": f"Bearer {token2}"},
    )
    assert r403.status_code == 403


async def _mkdir_role(client: AsyncClient, s: AsyncSession, role_key: str, perms: list[str]) -> str:
    rid = (
        await s.execute(
            text(
                "INSERT INTO public.sys_role (id, role_key, role_name, data_scope)"
                " VALUES (gen_random_uuid(), :k, :k, 'SELF') RETURNING id"
            ),
            {"k": role_key},
        )
    ).scalar_one()
    return str(rid)


async def _default_tenant_id(s: AsyncSession) -> str:
    return str(
        (
            await s.execute(text("SELECT id FROM public.sys_tenant WHERE tenant_key='default'"))
        ).scalar_one()
    )


# ============ 直连 LLM 出口归因(llm-usage-provenance) ============


def _records_via() -> dict[str, Any]:
    """三条不同出口的记录;direct 参与非计费事件,muniu/unknown 不转发。"""
    return {
        "records": [
            {
                "record_id": str(uuid.uuid4()),
                "trace_id": "tr-v1",
                "tenant_key": "default",
                "model": "qwen-plus",
                "task": "SQL_GEN",
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
                "via": "direct",
            },
            {
                "record_id": str(uuid.uuid4()),
                "trace_id": "tr-v1",
                "tenant_key": "default",
                "model": "qwen-plus",
                "task": "SUMMARIZE",
                "prompt_tokens": 20,
                "completion_tokens": 5,
                "total_tokens": 25,
                "via": "muniu",
            },
            {
                "record_id": str(uuid.uuid4()),
                "trace_id": "tr-v1",
                "tenant_key": "default",
                "model": "qwen-turbo",
                "task": "TITLER",
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "total_tokens": 2,
                "via": "unknown",
            },
        ]
    }


async def test_report_record_id_idempotent_and_via_persisted(
    client: AsyncClient, session: AsyncSession
) -> None:
    """record_id 作行 ID:重投不重复落库(accepted 只计首次),via 原值落库。"""
    await seed_all(session, get_settings())
    payload = _records_via()
    r = await client.post("/internal/llm-usage", headers=INTERNAL, json=payload)
    assert r.status_code == 200
    assert r.json()["accepted"] == 3
    r2 = await client.post("/internal/llm-usage", headers=INTERNAL, json=payload)
    assert r2.status_code == 200
    assert r2.json()["accepted"] == 0  # 同一 record_id 幂等
    rows = (
        await session.execute(
            text("SELECT id::text AS id, via FROM public.sys_llm_usage ORDER BY task")
        )
    ).all()
    assert len(rows) == 3
    assert {r.via for r in rows} == {"direct", "muniu", "unknown"}
    sent_ids = {rec["record_id"] for rec in payload["records"]}
    assert {r.id for r in rows} == sent_ids


async def test_report_old_agent_rows_default_unknown(
    client: AsyncClient, session: AsyncSession
) -> None:
    """旧 agent 不带 record_id/via:行 ID 自生成,via 落 unknown。"""
    await seed_all(session, get_settings())
    await client.post("/internal/llm-usage", headers=INTERNAL, json=_records())
    rows = (
        await session.execute(text("SELECT via FROM public.sys_llm_usage WHERE trace_id='tr-u1'"))
    ).all()
    assert [r.via for r in rows] == ["unknown", "unknown"]


async def test_report_via_malformed_422(client: AsyncClient, session: AsyncSession) -> None:
    """via 取值域外 422(agent 侧应已归一;接口边界仍拒绝非法值)。"""
    await seed_all(session, get_settings())
    base = {"model": "qwen-plus", "task": "CHAT", "via": "gateway"}
    r = await client.post("/internal/llm-usage", headers=INTERNAL, json={"records": [base]})
    assert r.status_code == 422


class _EventReporter:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def enqueue(self, event: Any) -> None:
        self.events.append(event)


class _RuntimeStub:
    def __init__(self, reporter: _EventReporter) -> None:
        self.usage = reporter


async def test_direct_llm_event_enqueued_only_when_enabled(
    client: AsyncClient, session: AsyncSession, monkeypatch: Any
) -> None:
    """开启且 via=direct 才生成非计费 LLM 事件;重投不重复入队。"""
    from kongming.llmusage import events as llm_events

    await seed_all(session, get_settings())
    reporter = _EventReporter()
    monkeypatch.setattr(llm_events, "control_runtime_optional", lambda: _RuntimeStub(reporter))
    monkeypatch.setattr(
        llm_events,
        "get_settings",
        lambda: get_settings().model_copy(update={"control_llm_usage_report": True}),
    )
    payload = _records_via()
    r = await client.post("/internal/llm-usage", headers=INTERNAL, json=payload)
    assert r.status_code == 200
    assert len(reporter.events) == 1
    event = reporter.events[0]
    direct = payload["records"][0]
    assert event.event_id == direct["record_id"]
    assert event.kind == "LLM" and event.event_type == "llm.tokens"
    assert event.quantity == 15 and event.unit == "tokens"
    assert event.model == "qwen-plus" and event.tenant_key == "default"
    assert event.attributes == {}  # 无提示词/结果/费用/凭据
    # 重投:行不新增,事件不重复
    await client.post("/internal/llm-usage", headers=INTERNAL, json=payload)
    assert len(reporter.events) == 1


async def test_direct_llm_event_default_off(
    client: AsyncClient, session: AsyncSession, monkeypatch: Any
) -> None:
    """默认关闭:只有 direct 记录也不生成事件(零回归)。"""
    from kongming.llmusage import events as llm_events

    await seed_all(session, get_settings())
    reporter = _EventReporter()
    monkeypatch.setattr(llm_events, "control_runtime_optional", lambda: _RuntimeStub(reporter))
    monkeypatch.setattr(
        llm_events,
        "get_settings",
        lambda: get_settings().model_copy(update={"control_llm_usage_report": False}),
    )
    r = await client.post("/internal/llm-usage", headers=INTERNAL, json=_records_via())
    assert r.status_code == 200
    assert reporter.events == []


async def test_bot_direct_llm_event_enqueued(
    client: AsyncClient, session: AsyncSession, monkeypatch: Any
) -> None:
    """bot 同步落库路径与 agent 上报同口径:仅 via=direct 首次落库生成事件。"""
    from kongming.bot.adapters import UsageSinkAdapter
    from kongming.llmusage import events as llm_events

    await seed_all(session, get_settings())
    tid = (
        await session.execute(text("SELECT id FROM public.sys_tenant WHERE tenant_key='default'"))
    ).scalar_one()
    reporter = _EventReporter()
    monkeypatch.setattr(llm_events, "control_runtime_optional", lambda: _RuntimeStub(reporter))
    monkeypatch.setattr(
        llm_events,
        "get_settings",
        lambda: get_settings().model_copy(update={"control_llm_usage_report": True}),
    )
    adapter = UsageSinkAdapter()
    bot_id = str(uuid.uuid4())
    record: dict[str, Any] = {
        "record_id": str(uuid.uuid4()),
        "trace_id": "tr-bot-ev",
        "tenant_key": "default",
        "model": "qwen-plus",
        "task": "REACT",
        "prompt_tokens": 1,
        "completion_tokens": 1,
        "total_tokens": 2,
        "seq": 0,
        "via": "direct",
    }
    assert await adapter.insert_bot_usage([record], tenant_id=str(tid), bot_id=bot_id) == 1
    assert len(reporter.events) == 1
    event = reporter.events[0]
    assert event.event_id == record["record_id"]
    assert event.kind == "LLM" and event.quantity == 2 and event.unit == "tokens"
    assert event.model == "qwen-plus" and event.tenant_key == "default"
    # 重投:行与事件均幂等
    assert await adapter.insert_bot_usage([record], tenant_id=str(tid), bot_id=bot_id) == 0
    assert len(reporter.events) == 1
    # muniu 出口不生成事件
    muniu: dict[str, object] = {
        **record,
        "record_id": str(uuid.uuid4()),
        "trace_id": "tr-bot-ev-2",
        "seq": 1,
        "via": "muniu",
    }
    assert await adapter.insert_bot_usage([muniu], tenant_id=str(tid), bot_id=bot_id) == 1
    assert len(reporter.events) == 1


async def test_direct_llm_event_skips_failed_calls(
    client: AsyncClient, session: AsyncSession, monkeypatch: Any
) -> None:
    """失败调用只保留本地观测:同批 SUCCESS 入队一条,ERROR 零事件。"""
    from kongming.llmusage import events as llm_events

    await seed_all(session, get_settings())
    reporter = _EventReporter()
    monkeypatch.setattr(llm_events, "control_runtime_optional", lambda: _RuntimeStub(reporter))
    monkeypatch.setattr(
        llm_events,
        "get_settings",
        lambda: get_settings().model_copy(update={"control_llm_usage_report": True}),
    )
    base = {
        "trace_id": "tr-mix",
        "tenant_key": "default",
        "model": "qwen-plus",
        "task": "SQL_GEN",
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "via": "direct",
    }
    payload = {
        "records": [
            {**base, "record_id": str(uuid.uuid4()), "status": "SUCCESS", "total_tokens": 9},
            {**base, "record_id": str(uuid.uuid4()), "status": "ERROR"},
        ]
    }
    r = await client.post("/internal/llm-usage", headers=INTERNAL, json=payload)
    assert r.status_code == 200 and r.json()["accepted"] == 2
    assert len(reporter.events) == 1
    assert reporter.events[0].quantity == 9
    rows = (
        await session.execute(
            text("SELECT status FROM public.sys_llm_usage WHERE trace_id='tr-mix' ORDER BY status")
        )
    ).all()
    assert [r.status for r in rows] == ["ERROR", "SUCCESS"]

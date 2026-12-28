"""文档端点跨租户隔离:列表不可见、按 id 寻址不可达、试跑零命中、越界零副作用。"""

# pyright: reportPrivateUsage=false

import uuid

from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.config import get_settings
from kongming.datasource.cipher import get_cipher
from tests.doc_helpers import admin_login
from tests.test_toolcall import _bind

DOC = b"return policy: within 7 days. refund process: apply first."
PROBE = "/system/document/retrieval-probe"
_MISSING_DOC = "00000000-0000-7000-8000-000000000001"


class _StubExtractor:
    """零实体抽取替身(补抽端点只需走通「租户不可见 → 404」分支)。"""

    async def extract(self, parent_text: str, child_texts: list[str]) -> list[list[object]]:
        return [[] for _ in child_texts]


async def _other_tenant(session: AsyncSession) -> None:
    """建另一个租户并把管理员绑上去(同一账号跨租户访问是隔离测试的前提)。"""
    other_tid = str(uuid.uuid4())
    await session.execute(
        text(
            "INSERT INTO public.sys_tenant (id, tenant_key, tenant_name)"
            " VALUES (:i, 'other', '其他租户')"
        ),
        {"i": other_tid},
    )
    await session.commit()
    admin_uid = get_settings().admin_subject
    assert admin_uid
    await _bind(session, "sys_user_tenant", admin_uid, other_tid)


async def _create_datasource(session: AsyncSession, key: str, tenant_id: str) -> None:
    """为同租户创建第二个启用的数据源,用于文档跨数据源隔离测试。"""
    enc = get_cipher(get_settings().datasource_encrypt_key).encrypt("kongming")
    await session.execute(
        text(
            "INSERT INTO public.sys_datasource"
            " (id, datasource_key, name, tenant_id, host, port, database, username,"
            "  password_enc, default_schema, status)"
            " VALUES (gen_random_uuid(), :k, :k, :t, '127.0.0.1', 5432, 'kongming_test',"
            "         'kongming', :pe, 'public', 'ACTIVE')"
        ),
        {"k": key, "t": tenant_id, "pe": enc},
    )
    await session.commit()


async def _upload_doc(
    client: AsyncClient, headers: dict[str, str], datasource_key: str = "default"
) -> str:
    r = await client.post(
        "/system/document/upload",
        headers=headers,
        files={"file": ("policy.md", DOC, "text/markdown")},
        data={"datasource_key": datasource_key},
    )
    assert r.status_code == 200, r.text
    return str(r.json()["doc_id"])


async def test_document_endpoints_invisible_across_tenants(
    client: AsyncClient, session: AsyncSession
) -> None:
    """列表不含、删除 404、分块空、试跑零命中;越界调用对原租户零副作用。"""
    token = await admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    doc_id = await _upload_doc(client, headers)
    await _other_tenant(session)
    other = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "other"}

    listed = await client.get(
        "/system/document/documents", headers=other, params={"datasource_key": "default"}
    )
    assert listed.status_code == 200
    assert all(d["id"] != doc_id for d in listed.json())

    # 分块按租户过滤:另一租户与不存在文档同为 200 空列表(不泄露存在性)
    chunks = await client.get(f"/system/document/documents/{doc_id}/chunks", headers=other)
    assert chunks.status_code == 200 and chunks.json() == []
    missing = await client.get(f"/system/document/documents/{_MISSING_DOC}/chunks", headers=other)
    assert missing.status_code == 200 and missing.json() == []

    # 删除按租户过滤:另一租户与不存在文档同为 404 同形
    deleted = await client.delete(f"/system/document/documents/{doc_id}", headers=other)
    assert deleted.status_code == 404
    assert (
        await client.delete(f"/system/document/documents/{_MISSING_DOC}", headers=other)
    ).status_code == 404

    probe = await client.get(
        PROBE,
        headers=other,
        params={"datasource_key": "default", "question": "return policy"},
    )
    assert probe.status_code == 200
    assert probe.json()["parents"] == []
    assert probe.json()["fused_children"] == []

    # 原租户仍完整可见可删(越界调用未删数据、未改状态)
    mine = await client.get(f"/system/document/documents/{doc_id}/chunks", headers=headers)
    assert mine.status_code == 200 and mine.json()
    gone = await client.delete(f"/system/document/documents/{doc_id}", headers=headers)
    assert gone.status_code == 204


async def test_enrich_cross_tenant_404(client: AsyncClient, session: AsyncSession) -> None:
    """补抽端点:另一租户 404 同形(与不存在文档同形),原租户仍可补抽。"""
    import kongming.rag.entity_extract as ee

    token = await admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    doc_id = await _upload_doc(client, headers)
    await _other_tenant(session)
    other = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "other"}

    orig = ee.build_doc_entity_extractor
    ee.build_doc_entity_extractor = lambda settings=None: _StubExtractor()  # type: ignore[assignment]
    try:
        denied = await client.post(f"/system/document/documents/{doc_id}/enrich", headers=other)
        assert denied.status_code == 404
        assert denied.json()["detail"] == "NOT_FOUND"
        ok = await client.post(f"/system/document/documents/{doc_id}/enrich", headers=headers)
        assert ok.status_code == 200
        assert ok.json()["doc_id"] == doc_id
    finally:
        ee.build_doc_entity_extractor = orig  # type: ignore[assignment]


async def test_unbound_tenant_is_forbidden(client: AsyncClient, session: AsyncSession) -> None:
    """未绑定租户一律 403 TENANT_FORBIDDEN(先鉴权,再判定资源存在性)。"""
    token = await admin_login(session, client)
    r = await client.get(
        "/system/document/documents",
        headers={"Authorization": f"Bearer {token}", "X-Tenant-Id": "unbound-tenant"},
        params={"datasource_key": "default"},
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "TENANT_FORBIDDEN"


async def test_document_lists_are_bounded_and_pageable(
    client: AsyncClient, session: AsyncSession
) -> None:
    """列表端点有界且可翻页:limit/offset 生效、越界参数 422、翻页不重不漏。"""
    token = await admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    names = [f"page-{i}.md" for i in range(3)]
    for name in names:
        r = await client.post(
            "/system/document/upload",
            headers=headers,
            files={"file": (name, DOC, "text/markdown")},
            data={"datasource_key": "default"},
        )
        assert r.status_code == 200, r.text

    first = await client.get(
        "/system/document/documents", headers=headers, params={"limit": 2, "offset": 0}
    )
    assert first.status_code == 200 and len(first.json()) == 2
    second = await client.get(
        "/system/document/documents", headers=headers, params={"limit": 2, "offset": 2}
    )
    assert second.status_code == 200 and len(second.json()) == 1
    ids = [d["id"] for d in first.json() + second.json()]
    assert len(set(ids)) == 3  # 翻页不重
    assert {d["doc_name"] for d in first.json() + second.json()} == set(names)  # 不漏

    # 参数越界由框架拒绝(不静默夹到上限)
    assert (
        await client.get("/system/document/documents", headers=headers, params={"limit": 0})
    ).status_code == 422
    assert (
        await client.get("/system/document/documents", headers=headers, params={"limit": 1001})
    ).status_code == 422
    assert (
        await client.get("/system/document/documents", headers=headers, params={"offset": -1})
    ).status_code == 422

    doc_id = ids[0]
    chunks = await client.get(
        f"/system/document/documents/{doc_id}/chunks", headers=headers, params={"limit": 1}
    )
    assert chunks.status_code == 200 and len(chunks.json()) == 1
    assert (
        await client.get(
            f"/system/document/documents/{doc_id}/chunks", headers=headers, params={"limit": 2001}
        )
    ).status_code == 422


async def test_document_endpoints_isolated_by_datasource(
    client: AsyncClient, session: AsyncSession
) -> None:
    """同租户文档端点按数据源隔离:跨数据源列表为空、删除 404、省略 key 不能命中他源文档。"""
    token = await admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    tid = str(
        (
            await session.execute(
                text("SELECT id FROM public.sys_tenant WHERE tenant_key='default'")
            )
        ).scalar_one()
    )
    await _create_datasource(session, "ds_a", tid)
    await _create_datasource(session, "ds_b", tid)
    doc_id = await _upload_doc(client, headers, datasource_key="ds_a")

    mine = await client.get(
        f"/system/document/documents/{doc_id}/chunks",
        headers=headers,
        params={"datasource_key": "ds_a"},
    )
    assert mine.status_code == 200 and mine.json()

    for params in ({"datasource_key": "ds_b"}, {}):
        chunks = await client.get(
            f"/system/document/documents/{doc_id}/chunks", headers=headers, params=params
        )
        assert chunks.status_code == 200 and chunks.json() == []
        deleted = await client.delete(
            f"/system/document/documents/{doc_id}", headers=headers, params=params
        )
        assert deleted.status_code == 404

    gone = await client.delete(
        f"/system/document/documents/{doc_id}",
        headers=headers,
        params={"datasource_key": "ds_a"},
    )
    assert gone.status_code == 204

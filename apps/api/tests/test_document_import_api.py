"""文档导入 API:权限/租户/取消/冲突/大小与开关。"""
# pyright: reportPrivateUsage=false

import asyncio
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.seed import seed_all
from kongming.config import get_settings
from kongming.rag import document_import_router
from kongming.rag import router as rag_router_module
from tests.conftest import MakeUser
from tests.test_doc_entity_recall import _admin_login
from tests.test_toolcall import _bind, _login


def _enabled_settings(tmp_path: Path, **updates: object):
    return get_settings().model_copy(
        update={
            "doc_import_enabled": True,
            "doc_import_storage_dir": str(tmp_path),
            **updates,
        }
    )


async def test_create_get_list_cancel(
    client: AsyncClient, session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_all(session, get_settings())
    settings = _enabled_settings(tmp_path)
    monkeypatch.setattr(document_import_router, "get_settings", lambda: settings)
    token = await _admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    r = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("a.txt", b"hello world\n\nsecond paragraph", "text/plain")},
        data={"datasource_key": "default", "parse_profile": "auto"},
    )
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    got = await client.get(f"/system/document/imports/{job_id}", headers=headers)
    assert got.status_code == 200 and got.json()["status"] == "QUEUED"
    listed = await client.get(
        "/system/document/imports", headers=headers, params={"datasource_key": "default"}
    )
    assert listed.status_code == 200 and any(x["id"] == job_id for x in listed.json())
    cancel = await client.post(f"/system/document/imports/{job_id}/cancel", headers=headers)
    assert cancel.status_code == 200 and cancel.json()["status"] == "CANCELLED"
    again = await client.post(f"/system/document/imports/{job_id}/cancel", headers=headers)
    assert again.status_code == 404


async def test_disabled_and_conflict_and_bad_profile(
    client: AsyncClient, session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_all(session, get_settings())
    disabled = get_settings().model_copy(update={"doc_import_enabled": False})
    monkeypatch.setattr(document_import_router, "get_settings", lambda: disabled)
    token = await _admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    r = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    assert r.status_code == 400 and r.json()["detail"] == "DOC_IMPORT_DISABLED"

    enabled = _enabled_settings(tmp_path)
    monkeypatch.setattr(document_import_router, "get_settings", lambda: enabled)
    bad = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"datasource_key": "default", "parse_profile": "fast"},
    )
    assert bad.status_code == 400 and bad.json()["detail"] == "INVALID_PARSE_PROFILE"
    first = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    assert first.status_code == 202
    second = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    assert second.status_code == 409


async def test_size_limit(
    client: AsyncClient, session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_all(session, get_settings())
    settings = _enabled_settings(tmp_path, doc_import_max_bytes=1)
    monkeypatch.setattr(document_import_router, "get_settings", lambda: settings)
    token = await _admin_login(session, client)
    r = await client.post(
        "/system/document/imports",
        headers={"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"},
        files={"file": ("a.txt", b"too-big", "text/plain")},
        data={"datasource_key": "default"},
    )
    assert r.status_code == 400 and r.json()["detail"] == "文件超大小上限"
    found = await asyncio.to_thread(lambda: list(tmp_path.rglob("source")))
    assert found == []


async def test_import_permission_forged_ds_and_cross_tenant(
    client: AsyncClient,
    session: AsyncSession,
    tmp_path: Path,
    make_user: MakeUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_all(session, get_settings())
    settings = _enabled_settings(tmp_path)
    monkeypatch.setattr(document_import_router, "get_settings", lambda: settings)
    adm = await _admin_login(session, client)
    admin_headers = {"Authorization": f"Bearer {adm}", "X-Tenant-Id": "default"}
    plain = await make_user("import_plain")
    r = await client.post(
        "/system/document/imports",
        headers={"Authorization": f"Bearer {_login(plain)}"},
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    assert r.status_code == 403
    forged = await client.post(
        "/system/document/imports",
        headers=admin_headers,
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"datasource_key": "nope"},
    )
    assert forged.status_code == 400 and forged.json()["detail"] == "DATASOURCE_INVALID"
    created = await client.post(
        "/system/document/imports",
        headers=admin_headers,
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    assert created.status_code == 202
    job_id = created.json()["job_id"]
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
    r2 = await client.get(
        f"/system/document/imports/{job_id}",
        headers={"Authorization": f"Bearer {adm}", "X-Tenant-Id": "other"},
    )
    assert r2.status_code == 404


async def test_get_missing_job(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_all(session, get_settings())
    token = await _admin_login(session, client)
    r = await client.get(
        "/system/document/imports/00000000-0000-7000-8000-000000000000",
        headers={"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"},
    )
    assert r.status_code == 404


async def test_import_uses_own_size_limit(
    client: AsyncClient, session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """异步导入按 KM_DOC_IMPORT_MAX_BYTES 读取,不被旧上传 1MB/10MB 分档截断。"""
    await seed_all(session, get_settings())
    settings = _enabled_settings(tmp_path, doc_import_max_bytes=16)
    legacy = settings.model_copy(
        update={"rag_text_upload_max_bytes": 1, "rag_binary_upload_max_bytes": 1}
    )
    monkeypatch.setattr(document_import_router, "get_settings", lambda: settings)
    monkeypatch.setattr(rag_router_module, "get_settings", lambda: legacy)
    token = await _admin_login(session, client)
    r = await client.post(
        "/system/document/imports",
        headers={"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"},
        files={"file": ("b.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    assert r.status_code == 202, r.text


async def test_invalid_job_id_is_404(
    client: AsyncClient, session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_all(session, get_settings())
    monkeypatch.setattr(document_import_router, "get_settings", lambda: _enabled_settings(tmp_path))
    token = await _admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    bad = "/system/document/imports/not-a-uuid"
    assert (await client.get(bad, headers=headers)).status_code == 404
    assert (await client.post(f"{bad}/cancel", headers=headers)).status_code == 404
    assert (await client.post(f"{bad}/retry", headers=headers)).status_code == 404

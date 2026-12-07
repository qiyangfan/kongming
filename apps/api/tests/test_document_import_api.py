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
from tests.doc_helpers import admin_login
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
    token = await admin_login(session, client)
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
    token = await admin_login(session, client)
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
    token = await admin_login(session, client)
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
    adm = await admin_login(session, client)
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
    token = await admin_login(session, client)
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
    token = await admin_login(session, client)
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
    token = await admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    bad = "/system/document/imports/not-a-uuid"
    assert (await client.get(bad, headers=headers)).status_code == 404
    assert (await client.post(f"{bad}/cancel", headers=headers)).status_code == 404
    assert (await client.post(f"{bad}/retry", headers=headers)).status_code == 404


async def test_retry_reuses_source_and_creates_new_job(
    client: AsyncClient, session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取消后重试:复用保留源文件创建新 QUEUED 作业,原作业保持终态。"""
    await seed_all(session, get_settings())
    settings = _enabled_settings(tmp_path)
    monkeypatch.setattr(document_import_router, "get_settings", lambda: settings)
    token = await admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    payload = b"hello world\n\nsecond paragraph"
    created = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("retry.txt", payload, "text/plain")},
        data={"datasource_key": "default"},
    )
    assert created.status_code == 202
    old_id = created.json()["job_id"]
    assert (
        await client.post(f"/system/document/imports/{old_id}/cancel", headers=headers)
    ).status_code == 200

    retried = await client.post(f"/system/document/imports/{old_id}/retry", headers=headers)
    assert retried.status_code == 202, retried.text
    new_id = retried.json()["job_id"]
    assert new_id != old_id

    new_job = await client.get(f"/system/document/imports/{new_id}", headers=headers)
    assert new_job.status_code == 200
    body = new_job.json()
    assert body["status"] == "QUEUED"
    assert body["doc_name"] == "retry.txt"
    old_job = await client.get(f"/system/document/imports/{old_id}", headers=headers)
    assert old_job.json()["status"] == "CANCELLED"

    # 源文件按新作业 id 重新落盘,内容与原始上传一致
    from kongming.rag.document_imports import DocumentImportStorage

    row = (
        await session.execute(
            text("SELECT source_path FROM rag.document_import_jobs WHERE id=:i"), {"i": new_id}
        )
    ).scalar_one()
    assert row
    assert await DocumentImportStorage(tmp_path).read_source(str(row)) == payload


async def test_retry_rejects_non_terminal_missing_source_and_conflict(
    client: AsyncClient, session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重试前置:活动作业 409、源文件缺失 400、同名活动作业 409。"""
    await seed_all(session, get_settings())
    settings = _enabled_settings(tmp_path)
    monkeypatch.setattr(document_import_router, "get_settings", lambda: settings)
    token = await admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}

    active = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    active_id = active.json()["job_id"]
    not_terminal = await client.post(f"/system/document/imports/{active_id}/retry", headers=headers)
    assert not_terminal.status_code == 409
    assert not_terminal.json()["detail"] == "IMPORT_NOT_TERMINAL"

    # 取消后源文件被人为删除 → 400 SOURCE_MISSING(不建新作业)
    await client.post(f"/system/document/imports/{active_id}/cancel", headers=headers)
    row = (
        await session.execute(
            text("SELECT source_path FROM rag.document_import_jobs WHERE id=:i"),
            {"i": active_id},
        )
    ).scalar_one()
    (tmp_path / str(row)).unlink()
    missing = await client.post(f"/system/document/imports/{active_id}/retry", headers=headers)
    assert missing.status_code == 400
    assert missing.json()["detail"] == "SOURCE_MISSING"

    # 同名活动作业占位 → 409(活动唯一索引冲突),不产生新作业;源文件仍在才走到建作业
    keep = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("keep.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    keep_id = keep.json()["job_id"]
    await client.post(f"/system/document/imports/{keep_id}/cancel", headers=headers)
    occupied = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("keep.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    assert occupied.status_code == 202
    conflict = await client.post(f"/system/document/imports/{keep_id}/retry", headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["detail"] == "同一文档已有导入作业"


async def test_retry_disabled_and_cross_tenant(
    client: AsyncClient, session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重试开关与租户边界:未启用 400,另一租户 404 同形。"""
    await seed_all(session, get_settings())
    settings = _enabled_settings(tmp_path)
    monkeypatch.setattr(document_import_router, "get_settings", lambda: settings)
    token = await admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    created = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("b.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    job_id = created.json()["job_id"]
    await client.post(f"/system/document/imports/{job_id}/cancel", headers=headers)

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
    denied = await client.post(
        f"/system/document/imports/{job_id}/retry",
        headers={"Authorization": f"Bearer {token}", "X-Tenant-Id": "other"},
    )
    assert denied.status_code == 404

    disabled = get_settings().model_copy(update={"doc_import_enabled": False})
    monkeypatch.setattr(document_import_router, "get_settings", lambda: disabled)
    off = await client.post(f"/system/document/imports/{job_id}/retry", headers=headers)
    assert off.status_code == 400
    assert off.json()["detail"] == "DOC_IMPORT_DISABLED"


async def test_import_rejects_section_separator_in_name(
    client: AsyncClient, session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """异步导入同样拒含「 §」的文档名(与同步上传同口径)。"""
    await seed_all(session, get_settings())
    settings = _enabled_settings(tmp_path)
    monkeypatch.setattr(document_import_router, "get_settings", lambda: settings)
    token = await admin_login(session, client)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    r = await client.post(
        "/system/document/imports",
        headers=headers,
        files={"file": ("A § B.txt", b"hello", "text/plain")},
        data={"datasource_key": "default"},
    )
    assert r.status_code == 400
    assert "§" in r.json()["detail"]

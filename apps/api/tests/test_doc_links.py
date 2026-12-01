"""文档结构图:链接提取与入库落表。"""
# pyright: reportPrivateUsage=false

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.rag.doc_links import extract_document_links, normalize_link_key


def test_extract_document_links_normalizes_and_dedupes() -> None:
    text = (
        "参见 [EndpointSlices](/zh-cn/docs/concepts/services-networking/endpoint-slices/) "
        "和 [EndpointSlices](/zh-cn/docs/concepts/services-networking/endpoint-slices/#api)。"
    )
    links = extract_document_links(text)
    assert len(links) == 1
    assert links[0]["target_key"] == "endpointslice"
    assert links[0]["target_title"] == "EndpointSlices"


def test_extract_document_links_skips_anchor_only() -> None:
    assert extract_document_links("见 [本节](#section)") == []
    assert normalize_link_key("服务（Service）.md") == "服务service"


def test_extract_document_links_skips_images() -> None:
    """图片语法不是跨文档链接:不能把图片地址当成目标文档。"""
    links = extract_document_links("![架构图](diagram.png) 与 [目标](target.md)")
    assert [link["target_key"] for link in links] == ["target"]


def test_normalize_link_key_keeps_version_suffix() -> None:
    """「1.28」是标题的一部分,不是扩展名:文档名与链接标题必须落到同一个键。"""
    assert normalize_link_key("Kubernetes 1.28.md") == normalize_link_key("Kubernetes 1.28")
    assert normalize_link_key("Kubernetes 1.28") == "kubernetes128"


async def test_upload_populates_document_links(client: AsyncClient, session: AsyncSession) -> None:
    from sqlalchemy import text

    from kongming.auth.seed import seed_all
    from kongming.config import get_settings
    from tests.test_toolcall import _login

    await seed_all(session, get_settings())
    token = _login(get_settings().admin_subject)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    r = await client.post(
        "/system/document/upload",
        headers=headers,
        files={
            "file": (
                "链接源.md",
                (
                    b"# Source\n\nSee [EndpointSlice]"
                    b"(/zh-cn/docs/concepts/services-networking/endpoint-slices/)."
                ),
                "text/markdown",
            )
        },
        data={"datasource_key": "default"},
    )
    assert r.status_code == 200
    rows = (
        await session.execute(
            text(
                "SELECT target_key, source_parent_id IS NOT NULL AS has_parent"
                " FROM rag.document_links WHERE tenant_id="
                "(SELECT id FROM public.sys_tenant WHERE tenant_key='default')"
            )
        )
    ).all()
    assert rows
    assert any(row.target_key == "endpointslice" and row.has_parent for row in rows)


async def test_rebuild_document_links_is_idempotent(
    client: AsyncClient, session: AsyncSession
) -> None:
    """存量回填按源文档覆盖:重复执行不产生重复链接行。"""
    from sqlalchemy import text

    from kongming.auth.seed import seed_all
    from kongming.config import get_settings
    from kongming.rag.documents_repo import SqlDocumentRepo
    from tests.test_toolcall import _login

    await seed_all(session, get_settings())
    token = _login(get_settings().admin_subject)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    r = await client.post(
        "/system/document/upload",
        headers=headers,
        files={
            "file": (
                "回填源.md",
                b"# Source\n\nSee [EndpointSlice](/docs/endpoint-slices/).",
                "text/markdown",
            )
        },
        data={"datasource_key": "default"},
    )
    assert r.status_code == 200
    doc_id = str(r.json()["doc_id"])
    tenant_id = str(
        (
            await session.execute(
                text("SELECT id FROM public.sys_tenant WHERE tenant_key='default'")
            )
        ).scalar_one()
    )
    repo = SqlDocumentRepo(session)
    await repo.rebuild_links_for_document(
        tenant_id=tenant_id, datasource_key="default", document_id=doc_id
    )
    await repo.rebuild_links_for_document(
        tenant_id=tenant_id, datasource_key="default", document_id=doc_id
    )
    count = (
        await session.execute(
            text(
                "SELECT count(*) FROM rag.document_links"
                " WHERE source_document_id=:d AND tenant_id=:t"
            ),
            {"d": doc_id, "t": tenant_id},
        )
    ).scalar_one()
    assert count == 1

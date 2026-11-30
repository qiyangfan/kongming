"""实体图邻居路:种子/共享门槛/一跳/配额/租户数据源/空索引零回归/异常降级。"""
# pyright: reportPrivateUsage=false

from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.seed import seed_all
from kongming.config import get_settings
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.documents_service import (
    EntityGraphLimits,
    build_entity_graph_state,
    probe_docs,
    upload_document,
)
from tests.test_doc_entity_recall import (
    _FakeExtractor,
    _first_child_id,
    _seed_entity,
    _tid_default,
)


class _RankedEmbedder:
    """文档名→正交向量;问题向量固定指向 a.md,保证种子选择确定性。"""

    names = ("a.md", "b.md", "c.md", "d.md", "e.md", "other.md")

    async def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for item in texts:
            vec = [0.0] * 2560
            idx = next((i for i, name in enumerate(self.names) if name in item), 0)
            vec[idx] = 1.0
            out.append(vec)
        return out


async def _upload(
    session: AsyncSession,
    embedder: _RankedEmbedder,
    *,
    tenant_id: str,
    doc_name: str,
    datasource_key: str = "default",
) -> str:
    repo = SqlDocumentRepo(session)
    doc_id, _, _ = await upload_document(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        doc_name=doc_name,
        text=f"# {doc_name}\n\nVIP 会员享专属通道,逾期费率 0.5 元每日每部。\n",
    )
    await repo.commit()
    return doc_id


async def _parent_id(session: AsyncSession, doc_id: str) -> str:
    return str(
        (
            await session.execute(
                text(
                    "SELECT id FROM rag.document_chunks"
                    " WHERE document_id=:d AND chunk_level='PARENT'"
                ),
                {"d": doc_id},
            )
        ).scalar_one()
    )


async def _seed_doc(
    session: AsyncSession,
    *,
    tenant_id: str,
    doc_id: str,
    names: list[str],
    datasource_key: str = "default",
) -> str:
    chunk_id = await _first_child_id(session, doc_id)
    for name in names:
        await _seed_entity(
            session,
            chunk_id=chunk_id,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            name=name,
        )
    return chunk_id


async def _setup_graph(
    session: AsyncSession,
) -> tuple[str, _RankedEmbedder, dict[str, str], dict[str, str]]:
    """a/b/d 共享 X+Y,c 仅 X,e 仅 Y(只能经 b 二跳到达),other 跨数据源。"""
    await seed_all(session, get_settings())
    tid = await _tid_default(session)
    embedder = _RankedEmbedder()
    docs: dict[str, str] = {}
    children: dict[str, str] = {}
    for name, entities, ds in (
        ("a.md", ["X", "Y"], "default"),
        ("b.md", ["X", "Y"], "default"),
        ("c.md", ["X"], "default"),
        ("d.md", ["X", "Y"], "default"),
        ("e.md", ["Y", "Z"], "default"),
        ("other.md", ["X", "Y"], "other"),
    ):
        docs[name] = await _upload(
            session, embedder, tenant_id=tid, doc_name=name, datasource_key=ds
        )
        children[name] = await _seed_doc(
            session,
            tenant_id=tid,
            doc_id=docs[name],
            names=entities,
            datasource_key=ds,
        )
    return tid, embedder, docs, children


def test_graph_state_reasons() -> None:
    counts = {
        "documents_total": 1,
        "documents_with_entities": 1,
        "parents_total": 1,
        "parents_with_entities": 1,
        "children_total": 2,
        "children_with_entities": 1,
        "entity_rows": 2,
        "distinct_names": 2,
    }
    assert (
        build_entity_graph_state(
            switch=False, extractor_present=True, coverage=counts, min_coverage=0.3
        ).reason
        == "graph_disabled"
    )
    assert (
        build_entity_graph_state(
            switch=True, extractor_present=False, coverage=counts, min_coverage=0.3
        ).reason
        == "entity_disabled"
    )
    empty = {**counts, "entity_rows": 0}
    assert (
        build_entity_graph_state(
            switch=True, extractor_present=True, coverage=empty, min_coverage=0.3
        ).reason
        == "empty_index"
    )
    assert (
        build_entity_graph_state(
            switch=True, extractor_present=True, coverage=counts, min_coverage=0.9
        ).reason
        == "coverage_low"
    )
    ok = build_entity_graph_state(
        switch=True, extractor_present=True, coverage=counts, min_coverage=0.3
    )
    assert ok.active and ok.reason == "ok" and ok.coverage["children_coverage"] == 0.5


async def test_seed_entities_and_neighbor_filters(session: AsyncSession) -> None:
    """共享 ≥2、排除种子、只一跳、租户+数据源双过滤。"""
    tid, _, docs, children = await _setup_graph(session)
    repo = SqlDocumentRepo(session)
    seed_names, rows = await repo.neighbor_children(
        tenant_id=tid,
        datasource_key="default",
        seed_ids=[children["a.md"]],
        entity_seed_max=20,
        limit=20,
    )
    assert seed_names == ["x", "y"]
    parent_ids = {str(r["parent_id"]) for r in rows}
    assert parent_ids == {
        await _parent_id(session, docs["b.md"]),
        await _parent_id(session, docs["d.md"]),
    }
    assert all(int(r["match_count"]) == 2 for r in rows)


async def test_probe_neighbor_path_and_quota(session: AsyncSession) -> None:
    tid, embedder, docs, _ = await _setup_graph(session)
    out = await probe_docs(
        SqlDocumentRepo(session),
        embedder,
        tenant_id=tid,
        datasource_key="default",
        question="VIP",
        parent_top_k=5,
        entity_extractor=_FakeExtractor(),
        entity_graph=EntityGraphLimits(
            seed_limit=1, entity_seed_max=20, neighbor_quota=1, min_coverage=0.0
        ),
    )
    graph = out["entity_graph"]
    assert graph["switch"] is True
    assert graph["active"] is True
    assert graph["reason"] == "ok"
    assert graph["seed_children"] == 1
    assert graph["seed_entities"] == 2
    assert graph["candidates"] == 2
    assert graph["truncated"] is True
    neighbor = out["paths"]["neighbor"]
    assert len(neighbor) == 1
    assert neighbor[0]["score"] == 2.0
    assert neighbor[0]["parent_id"] in {
        await _parent_id(session, docs["b.md"]),
        await _parent_id(session, docs["d.md"]),
    }
    assert set(neighbor[0]) == {"child_id", "parent_id", "score"}


async def test_probe_empty_index_zero_regression(session: AsyncSession) -> None:
    """图关与图开但索引为空时,父块结果一致且不出现邻居路。"""
    await seed_all(session, get_settings())
    tid = await _tid_default(session)
    embedder = _RankedEmbedder()
    for name in ("a.md", "b.md"):
        await _upload(session, embedder, tenant_id=tid, doc_name=name, datasource_key="empty")
    repo = SqlDocumentRepo(session)
    question = "VIP"
    common: dict[str, Any] = {
        "tenant_id": tid,
        "datasource_key": "empty",
        "question": question,
        "parent_top_k": 5,
        "entity_extractor": _FakeExtractor(),
    }
    off = await probe_docs(repo, embedder, **common)
    on = await probe_docs(
        repo,
        embedder,
        **common,
        entity_graph=EntityGraphLimits(min_coverage=0.0),
    )
    assert "neighbor" not in off["paths"]
    assert "neighbor" not in on["paths"]
    assert off["entity_graph"]["reason"] == "graph_disabled"
    assert off["entity_graph"]["coverage"]["children_total"] == 2
    assert on["entity_graph"]["reason"] == "empty_index"
    assert on["entity_graph"]["active"] is False
    assert [p["source_ref"] for p in off["parents"]] == [p["source_ref"] for p in on["parents"]]


async def test_probe_neighbor_error_degrades(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    tid, embedder, _, _ = await _setup_graph(session)
    repo = SqlDocumentRepo(session)

    async def _boom(**_: object) -> list[dict[str, Any]]:
        raise RuntimeError("neighbor db down")

    repo.neighbor_children = _boom  # type: ignore[method-assign]
    out = await probe_docs(
        repo,
        embedder,
        tenant_id=tid,
        datasource_key="default",
        question="VIP",
        parent_top_k=5,
        entity_extractor=_FakeExtractor(),
        entity_graph=EntityGraphLimits(
            seed_limit=1, entity_seed_max=20, neighbor_quota=10, min_coverage=0.0
        ),
    )
    assert "neighbor" not in out["paths"]
    assert out["entity_graph"]["active"] is False
    assert out["entity_graph"]["reason"] == "error"
    assert out["parents"]

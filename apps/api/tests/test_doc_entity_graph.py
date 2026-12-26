"""实体图跨文档桥接:锚点/共享门槛/一跳/配额/标题主体桥/租户数据源/未就绪零回归/异常降级。"""

# pyright: reportPrivateUsage=false

from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.seed import seed_all
from kongming.config import get_settings
from kongming.rag.documents_ingest import (
    _title_subject_seed,
    _title_subject_variants,
    build_entity_graph_state,
    upload_document,
)
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.documents_retrieval import probe_docs
from tests.doc_helpers import tid_default
from tests.test_doc_entity_recall import _FakeExtractor, _first_child_id, _seed_entity


class _RankedEmbedder:
    """文档名→正交向量;问题向量固定指向 a.md,保证种子选择确定性。

    填充文档也各占一维(否则全部落到 a.md 同向量,污染种子选择)。"""

    names = ("a.md", "b.md", "c.md", "d.md", "e.md", "other.md") + tuple(
        f"f{i}.md" for i in range(8)
    )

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
    text_body: str | None = None,
) -> str:
    repo = SqlDocumentRepo(session)
    doc_id, _, _ = await upload_document(
        repo,
        embedder,
        tenant_id=tenant_id,
        datasource_key=datasource_key,
        doc_name=doc_name,
        text=text_body or f"# {doc_name}\n\nVIP 会员享专属通道,逾期费率 0.5 元每日每部。\n",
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
            role="OPERATOR",
        )
    return chunk_id


async def _setup_graph(
    session: AsyncSession,
) -> tuple[str, _RankedEmbedder, dict[str, str], dict[str, str]]:
    """a/b/d 共享两组锚点,c/e 只含非查询实体,other 跨数据源。

    另建 8 份填充文档并各带一个独有锚点:锚点文档级 df 上限是 25%×「已建索引
    文档数」,13 份时 3 份共享仍属稀有,符合“泛化实体不桥接”的判定。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    embedder = _RankedEmbedder()
    docs: dict[str, str] = {}
    children: dict[str, str] = {}
    for name, entities, ds in (
        ("a.md", ["ACME AIR", "BETA AIR"], "default"),
        ("b.md", ["ACME AIR", "BETA AIR"], "default"),
        ("c.md", ["GAMMA AIR"], "default"),
        ("d.md", ["ACME AIR", "BETA AIR"], "default"),
        ("e.md", ["DELTA AIR"], "default"),
        ("other.md", ["ACME AIR", "BETA AIR"], "other"),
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
    for i in range(8):
        filler_id = await _upload(
            session, embedder, tenant_id=tid, doc_name=f"f{i}.md", datasource_key="default"
        )
        # 填充文档各带一个独有锚点:df 上限的分母是「已建索引文档数」
        await _seed_doc(session, tenant_id=tid, doc_id=filler_id, names=[f"FILLER AIR {i}"])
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
    empty = {**counts, "entity_rows": 0}
    assert build_entity_graph_state(coverage=empty, min_coverage=0.3).reason == "empty_index"
    assert build_entity_graph_state(coverage=counts, min_coverage=0.9).reason == "coverage_low"
    ok = build_entity_graph_state(coverage=counts, min_coverage=0.3)
    assert ok.active and ok.reason == "ok" and ok.coverage["children_coverage"] == 0.5


async def test_seed_entities_and_neighbor_filters(session: AsyncSession) -> None:
    """共享 ≥2、排除种子文档、只一跳、租户+数据源双过滤、配额截断。"""
    tid, _, docs, children = await _setup_graph(session)
    repo = SqlDocumentRepo(session)
    seed_names, rows = await repo.neighbor_children(
        tenant_id=tid,
        datasource_key="default",
        seed_ids=[children["a.md"]],
        entity_seed_max=8,
        limit=20,
    )
    assert seed_names == ["acme air", "beta air"]
    parent_ids = {str(r["parent_id"]) for r in rows}
    assert parent_ids == {
        await _parent_id(session, docs["b.md"]),
        await _parent_id(session, docs["d.md"]),
    }
    assert all(int(r["match_count"]) == 2 for r in rows)
    # 配额截断:同一查询只回一条候选
    _, one = await repo.neighbor_children(
        tenant_id=tid,
        datasource_key="default",
        seed_ids=[children["a.md"]],
        entity_seed_max=8,
        limit=1,
    )
    assert len(one) == 1


async def test_title_subject_seed_and_bridge(session: AsyncSession) -> None:
    """标题主体:种子文档首父块给出主体,其他文档按该主体各补一条标题父块。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    embedder = _RankedEmbedder()
    seed_doc = await _upload(
        session,
        embedder,
        tenant_id=tid,
        doc_name="rpt1.md",
        text_body="# RPT-1 — ACME AIR\n\n种子文档正文。\n",
    )
    other_doc = await _upload(
        session,
        embedder,
        tenant_id=tid,
        doc_name="rpt2.md",
        text_body="# RPT-2 — ACME AIR\n\n其他文档正文。\n",
    )
    seed_child = await _first_child_id(session, seed_doc)
    other_child = await _first_child_id(session, other_doc)
    for chunk_id in (seed_child, other_child):
        await _seed_entity(
            session,
            chunk_id=chunk_id,
            tenant_id=tid,
            datasource_key="default",
            name="ACME AIR",
            role="OPERATOR",
        )
    repo = SqlDocumentRepo(session)
    content = await repo.seed_parent_content(
        tenant_id=tid, datasource_key="default", seed_ids=[seed_child]
    )
    assert content is not None and "ACME AIR" in content
    assert _title_subject_seed(content) == "acme air"
    rows = await repo.title_bridge_children(
        tenant_id=tid,
        datasource_key="default",
        seed_ids=[seed_child],
        name="acme air",
        limit=10,
    )
    assert [str(r["parent_id"]) for r in rows] == [await _parent_id(session, other_doc)]


def test_title_subject_variants_use_seed_prefix() -> None:
    assert _title_subject_variants(
        "aeroguard flight training center",
        ["aeroguard flight training", "acme air"],
    ) == ["aeroguard flight training center", "aeroguard flight training"]


async def test_anchor_evidence_children_returns_body_parent(session: AsyncSession) -> None:
    """标题父块之外再补正文证据父块;标题页与正文页各一条,互不替代。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    embedder = _RankedEmbedder()
    seed_doc = await _upload(
        session,
        embedder,
        tenant_id=tid,
        doc_name="rpt1.md",
        text_body="# RPT-1 — ACME AIR\n\n种子文档正文。\n",
    )
    other_doc = await _upload(
        session,
        embedder,
        tenant_id=tid,
        doc_name="rpt2.md",
        text_body="# RPT-2 — ACME AIR\n\n其他文档正文。\n\n## 详情\n\nOperator: ACME AIR\n",
    )
    seed_child = await _first_child_id(session, seed_doc)
    await _seed_entity(
        session,
        chunk_id=seed_child,
        tenant_id=tid,
        datasource_key="default",
        name="ACME AIR",
        role="OPERATOR",
    )
    rows = (
        (
            await session.execute(
                text(
                    "SELECT c.id, c.parent_id, p.seq FROM rag.document_chunks c"
                    " JOIN rag.document_chunks p ON p.id = c.parent_id"
                    " WHERE c.document_id=:d AND c.chunk_level='CHILD'"
                    " ORDER BY p.seq, c.seq"
                ),
                {"d": other_doc},
            )
        )
        .mappings()
        .all()
    )
    title_child = next(str(r["id"]) for r in rows if int(r["seq"]) == 0)
    body_child = next(str(r["id"]) for r in rows if int(r["seq"]) > 0)
    for chunk_id in (title_child, body_child):
        await _seed_entity(
            session,
            chunk_id=chunk_id,
            tenant_id=tid,
            datasource_key="default",
            name="ACME AIR",
            role="OPERATOR",
        )
    repo = SqlDocumentRepo(session)
    title_rows = await repo.title_bridge_children(
        tenant_id=tid,
        datasource_key="default",
        seed_ids=[seed_child],
        name="acme air",
        limit=10,
    )
    evidence_rows = await repo.anchor_evidence_children(
        tenant_id=tid,
        datasource_key="default",
        seed_ids=[seed_child],
        name="acme air",
        limit=10,
    )
    title_parent = next(str(r["parent_id"]) for r in rows if int(r["seq"]) == 0)
    body_parent = next(str(r["parent_id"]) for r in rows if int(r["seq"]) > 0)
    assert [str(r["parent_id"]) for r in title_rows] == [title_parent]
    assert [str(r["parent_id"]) for r in evidence_rows] == [body_parent]


async def test_seed_entities_prefer_seed_hit_chunk(session: AsyncSession) -> None:
    """整篇文档高频锚点不能挤掉种子命中块里的低频桥接键。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    embedder = _RankedEmbedder()
    body = "# 长文档\n\n" + "\n\n".join(f"## 小节{i}\n\n" + ("内容" * 80) for i in range(12))
    doc_id = await _upload(session, embedder, tenant_id=tid, doc_name="long.md", text_body=body)
    rows = (
        (
            await session.execute(
                text(
                    "SELECT id FROM rag.document_chunks"
                    " WHERE document_id=:d AND chunk_level='CHILD' ORDER BY seq"
                ),
                {"d": doc_id},
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) >= 2
    first_children = [str(row) for row in rows[:5]]
    last_child = str(rows[-1])
    for child in first_children:
        await _seed_entity(
            session,
            chunk_id=child,
            tenant_id=tid,
            datasource_key="default",
            name="ACME AIR",
            role="OPERATOR",
        )
    await _seed_entity(
        session,
        chunk_id=last_child,
        tenant_id=tid,
        datasource_key="default",
        name="PWC",
        role="ORG",
    )
    names = await SqlDocumentRepo(session)._entities._fetch_seed_entities(  # pyright: ignore[reportPrivateUsage]
        tenant_id=tid,
        datasource_key="default",
        chunk_ids=[last_child],
        limit=5,
    )
    assert names == ["pwc"]


async def test_seed_sibling_child_ids_dedupes_same_parent(session: AsyncSession) -> None:
    """同一父块的多个命中子块共享同一批兄弟,兄弟 id 不得重复(计数按唯一子块)。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    embedder = _RankedEmbedder()
    doc_id = await _upload(
        session,
        embedder,
        tenant_id=tid,
        doc_name="sib.md",
        text_body="# 长文档\n\n## 小节0\n\n" + ("内容" * 150) + "\n\n## 小节1\n\n尾部。\n",
    )
    rows = (
        (
            await session.execute(
                text(
                    "SELECT c.id, c.parent_id FROM rag.document_chunks c"
                    " WHERE c.document_id=:d AND c.chunk_level='CHILD' ORDER BY c.seq"
                ),
                {"d": doc_id},
            )
        )
        .mappings()
        .all()
    )
    groups: dict[str, list[str]] = {}
    for r in rows:
        groups.setdefault(str(r["parent_id"]), []).append(str(r["id"]))
    same_parent = next(ids for ids in groups.values() if len(ids) >= 2)
    siblings = await SqlDocumentRepo(session).seed_sibling_child_ids(
        tenant_id=tid,
        datasource_key="default",
        seed_ids=same_parent[:2],
    )
    assert len(siblings) == len(set(siblings))


async def test_probe_neighbor_path_and_candidates(session: AsyncSession) -> None:
    tid, embedder, docs, _ = await _setup_graph(session)
    out = await probe_docs(
        SqlDocumentRepo(session),
        embedder,
        tenant_id=tid,
        datasource_key="default",
        question="VIP 还出现在哪些文档",
        parent_top_k=5,
        entity_extractor=_FakeExtractor(),
    )
    graph = out["entity_graph"]
    assert graph["active"] is True
    assert graph["reason"] == "ok"
    assert graph["seed_children"] == 1
    assert graph["seed_entities"] == 2
    assert graph["candidates"] == 2
    assert graph["truncated"] is False
    # 可解释性:锚点名与被桥接进来的文档名(排查「为什么这份文档被桥接」)
    assert graph["seed_entity_names"] == ["acme air", "beta air"]
    assert set(graph["bridge_docs"]) == {"b.md", "d.md"}
    neighbor = out["paths"]["neighbor"]
    assert len(neighbor) == 2
    assert {n["parent_id"] for n in neighbor} == {
        await _parent_id(session, docs["b.md"]),
        await _parent_id(session, docs["d.md"]),
    }
    assert all(n["score"] == 2.0 for n in neighbor)
    assert set(neighbor[0]) == {"child_id", "parent_id", "score"}


async def test_probe_not_triggered_skips_graph(session: AsyncSession) -> None:
    """首轮命中已覆盖问句实体且问句无并列线索:不启用图路径。"""
    tid, embedder, _, _ = await _setup_graph(session)
    out = await probe_docs(
        SqlDocumentRepo(session),
        embedder,
        tenant_id=tid,
        datasource_key="default",
        question="VIP",
        parent_top_k=5,
        entity_extractor=_FakeExtractor(query_plan=lambda q: ["vip"]),
    )
    assert "neighbor" not in out["paths"]
    assert out["entity_graph"]["active"] is False
    assert out["entity_graph"]["reason"] == "not_triggered"
    assert out["entity_graph"]["seed_entity_names"] == []
    assert out["entity_graph"]["bridge_docs"] == []


async def test_probe_not_ready_zero_regression(session: AsyncSession) -> None:
    """未配置抽取与索引未就绪两种形态:父块结果一致且不出现邻居路。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    embedder = _RankedEmbedder()
    for name in ("a.md", "b.md"):
        await _upload(session, embedder, tenant_id=tid, doc_name=name, datasource_key="empty")
    repo = SqlDocumentRepo(session)
    common: dict[str, Any] = {
        "tenant_id": tid,
        "datasource_key": "empty",
        "question": "VIP 还出现在哪些文档",
        "parent_top_k": 5,
    }
    off = await probe_docs(repo, embedder, **common)
    on = await probe_docs(repo, embedder, **common, entity_extractor=_FakeExtractor())
    assert "neighbor" not in off["paths"]
    assert "neighbor" not in on["paths"]
    assert off["entity_graph"]["reason"] == "entity_disabled"
    # 无角色锚点时门禁直接判未就绪,图路径不启动(带结构证据的门控)
    assert on["entity_graph"]["reason"] == "no_anchor"
    assert on["entity_graph"]["active"] is False
    assert on["entity_graph"]["seed_entity_names"] == []
    assert on["entity_graph"]["bridge_docs"] == []
    assert [p["source_ref"] for p in off["parents"]] == [p["source_ref"] for p in on["parents"]]


async def test_probe_reports_jobs_pending_when_extraction_queued(session: AsyncSession) -> None:
    """作业未清空与无锚点是两种未就绪:前者索引在变,结果与基线不可比,须可区分。"""
    await seed_all(session, get_settings())
    tid = await tid_default(session)
    embedder = _RankedEmbedder()
    doc_id = await _upload(
        session, embedder, tenant_id=tid, doc_name="a.md", datasource_key="queued"
    )
    repo = SqlDocumentRepo(session)
    await repo.enqueue_entity_job(tenant_id=tid, datasource_key="queued", document_id=str(doc_id))
    await repo.commit()

    out = await probe_docs(
        repo,
        embedder,
        tenant_id=tid,
        datasource_key="queued",
        question="VIP 还出现在哪些文档",
        parent_top_k=5,
        entity_extractor=_FakeExtractor(),
    )
    assert out["entity_graph"]["active"] is False
    assert out["entity_graph"]["reason"] == "jobs_pending"
    # 试跑是诊断入口:门禁不通过也补齐覆盖计数
    assert "entity_rows" in out["entity_graph"]["coverage"]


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
        question="VIP 还出现在哪些文档",
        parent_top_k=5,
        entity_extractor=_FakeExtractor(),
    )
    assert "neighbor" not in out["paths"]
    assert out["entity_graph"]["active"] is False
    assert out["entity_graph"]["reason"] == "error"
    assert out["parents"]

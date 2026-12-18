# pyright: reportPrivateUsage=false
"""文档画像与实体链接:纯函数选择/合并口径 + 上传落库/级联/计划返回。"""

from typing import cast

from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.seed import seed_all
from kongming.config import get_settings
from kongming.rag.documents_linker import (
    ProfileAlias,
    ProfileHit,
    lexical_parent_scores,
    mentions_target,
    merge_link_parent_ids,
    select_links,
    title_aliases,
)
from kongming.rag.documents_service import build_profile_payload
from tests.test_toolcall import _login

DOC = """# Service

Service 为 Pod 更新 [EndpointSlice](/docs/endpoint-slices/)。
""".encode()


class _GraphFallbackRepo:
    def __init__(self) -> None:
        """建立图回退测试使用的父块与失败开关。"""
        self.graph_parents: dict[str, dict[str, object]] = {
            "graph-a": {
                "id": "p-a",
                "document_id": "graph-a",
                "content": "satellite handles blue green payload",
            },
            "graph-b": {
                "id": "p-b",
                "document_id": "graph-b",
                "content": "satellite handles blue green item",
            },
            "graph-z": {
                "id": "p-z",
                "document_id": "graph-z",
                "content": "satellite handles blue green payload",
            },
        }
        self.fail_graph_parent_read = False
        self.graph_parent_reads: list[list[str]] = []
        self.graph_links: list[dict[str, object]] = [
            {"target_title": "Graph A", "target_key": "grapha"},
            {"target_title": "Graph B", "target_key": "graphb"},
            {"target_title": "Graph Z", "target_key": "graphz"},
        ]

    async def fetch_parents(
        self, *, tenant_id: str, parent_ids: list[str]
    ) -> list[dict[str, object]]:
        """返回初始命中的服务父块。"""
        return [{"id": "p-service", "document_id": "service"}]

    async def parents_for_documents(
        self, *, tenant_id: str, document_ids: list[str]
    ) -> list[dict[str, object]]:
        """按目标文档返回父块,并可模拟图候选读取失败。"""
        if any(doc_id.startswith("graph-") for doc_id in document_ids):
            self.graph_parent_reads.append(document_ids)
        if self.fail_graph_parent_read and any(
            doc_id.startswith("graph-") for doc_id in document_ids
        ):
            raise RuntimeError("db down")
        rows: list[dict[str, object]] = [
            {
                "id": "p-service-target",
                "document_id": "service",
                "content": "service manual guidance",
            },
            {"id": "p-weak", "document_id": "weak", "content": "weak profile guidance"},
        ]
        rows.extend(
            self.graph_parents[doc_id] for doc_id in document_ids if doc_id in self.graph_parents
        )
        return [row for row in rows if row["document_id"] in document_ids]

    async def profile_aliases(
        self, *, tenant_id: str, datasource_key: str
    ) -> list[dict[str, object]]:
        """返回当前数据源中的服务、画像与图候选别名。"""
        return [
            {"document_id": "service", "title": "Service manual", "alias_keys": ["service"]},
            {"document_id": "weak", "title": "Weak profile", "alias_keys": ["weakprofile"]},
            {"document_id": "graph-a", "title": "Graph A", "alias_keys": ["grapha"]},
            {"document_id": "graph-b", "title": "Graph B", "alias_keys": ["graphb"]},
            {"document_id": "graph-z", "title": "Graph Z", "alias_keys": ["graphz"]},
        ]

    async def profile_candidates(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        vector: list[float],
        limit: int,
    ) -> list[dict[str, object]]:
        """按子句向量返回弱画像候选。"""
        score = 0.9 if vector == [0.1] else 0.6
        return [
            {
                "document_id": "weak",
                "title": "Weak profile",
                "alias_keys": ["weakprofile"],
                "score": score,
            }
        ]

    async def recall_parents_vector_in_documents(
        self, **_kwargs: object
    ) -> list[dict[str, object]]:
        """模拟没有向量补充命中。"""
        return []

    async def links_for_documents(
        self, *, tenant_id: str, datasource_key: str, document_ids: list[str]
    ) -> list[dict[str, object]]:
        """返回两个同分最高候选和一个低分候选。"""
        return self.graph_links


class _GraphFallbackEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        """为锚定查询返回测试向量。"""
        return [[0.3] for _ in texts]


async def _run_graph_fallback(
    repo: _GraphFallbackRepo,
) -> tuple[list[str], dict[str, object] | None]:
    """运行固定问句以核对图回退的不同结果。"""
    from kongming.rag.documents_link_resolution import apply_entity_links

    return await apply_entity_links(
        repo,  # type: ignore[arg-type]
        _GraphFallbackEmbedder(),  # type: ignore[arg-type]
        tenant_id="t",
        datasource_key="default",
        clauses=["Service overview?", "Which satellite handles blue green payload?"],
        clause_vectors=[[0.1], [0.2]],
        parent_ids=["p-service"],
        top_k=5,
    )


def _plan_clause(plan: dict[str, object] | None, index: int) -> dict[str, object]:
    """读取并校验指定子句的检索计划。"""
    assert plan is not None
    clauses = cast("list[object]", plan["clauses"])
    clause: object = clauses[index]
    assert isinstance(clause, dict)
    return cast("dict[str, object]", clause)


def test_profile_payload_uses_title_aliases_only() -> None:
    title, text, aliases = build_profile_payload(
        "服务（Service）.md",
        [
            {"level": "PARENT", "content": "# 服务\n\nService 为 Pod 更新 [EndpointSlice](x)。"},
            {"level": "CHILD", "content": "ignored"},
        ],
    )
    assert title == "服务（Service）"
    assert "Service 为 Pod" in text
    assert "service" in aliases
    assert "服务" in aliases
    assert "endpointslice" not in aliases  # 链接标题/章节标题不进精确别名


def test_title_aliases_keeps_version_suffix_as_part_of_key() -> None:
    assert "kubernetes128" in title_aliases("Kubernetes 1.28.md")


def test_lexical_parent_scores_prefers_rare_phrase() -> None:
    parents = [
        ("a", "Pod 集合在网络上公开出去"),
        ("b", "只要 Service 中的 Pod 集合发生变化,就会更新 EndpointSlice"),
        ("c", "定义 Service"),
    ]
    scores = lexical_parent_scores("Service 的 Pod 集合变化时由哪个对象承载端点", parents)
    assert scores[0][0] == "b"
    assert mentions_target(dict(parents)["b"], "endpointslice")


def test_select_links_exact_head_and_secondary_pronoun() -> None:
    aliases = [
        ProfileAlias("svc", "服务（Service）", ("service", "服务service")),
        ProfileAlias("eps", "EndpointSlice", ("endpointslice",)),
    ]
    clauses = ["Service 的 Pod 集合变化时由哪个对象承载端点", "它引用哪些 Pod"]
    links = select_links(
        clauses=clauses,
        aliases=aliases,
        profile_hits={
            0: [ProfileHit("eps", "EndpointSlice", ("endpointslice",), 0.82)],
            1: [ProfileHit("eps", "EndpointSlice", ("endpointslice",), 0.36)],
        },
        covered_documents={"svc"},
    )
    assert links[0].document_id == "svc"
    assert links[0].source == "exact"
    assert links[0].secondary_document_id == "eps"
    assert links[1].source == "pronoun"
    assert links[1].document_id == "eps"


def test_select_links_skips_ambiguous_exact_and_low_profile() -> None:
    aliases = [
        ProfileAlias("a", "同名", ("同名",)),
        ProfileAlias("b", "同名", ("同名",)),
    ]
    links = select_links(
        clauses=["同名文档怎么处理"],
        aliases=aliases,
        profile_hits={0: [ProfileHit("a", "同名", ("同名",), 0.3)]},
        covered_documents=set(),
    )
    assert links == []


def test_select_links_prefers_head_exact_over_higher_profile() -> None:
    aliases = [
        ProfileAlias("pod", "Pod", ("pod",)),
        ProfileAlias("vol", "卷", ("卷",)),
    ]
    links = select_links(
        clauses=["Pod 内多个容器如何共享数据"],
        aliases=aliases,
        profile_hits={0: [ProfileHit("vol", "卷", ("卷",), 0.75)]},
        covered_documents=set(),
    )
    assert links[0].document_id == "pod"
    assert links[0].source == "exact"


def test_select_links_does_not_repeat_selected_target() -> None:
    aliases = [
        ProfileAlias("a", "甲", ("甲",)),
        ProfileAlias("b", "乙", ("乙",)),
    ]
    links = select_links(
        clauses=["第一个问题", "第二个问题"],
        aliases=aliases,
        profile_hits={
            0: [ProfileHit("a", "甲", ("甲",), 0.9), ProfileHit("b", "乙", ("乙",), 0.8)],
            1: [ProfileHit("a", "甲", ("甲",), 0.9), ProfileHit("b", "乙", ("乙",), 0.8)],
        },
        covered_documents=set(),
    )
    assert [link.document_id for link in links] == ["a", "b"]


def test_merge_link_parents_keeps_original_head_and_caps() -> None:
    assert merge_link_parent_ids(["a", "b", "c", "d"], ["x", "y"], top_k=4) == [
        "a",
        "b",
        "x",
        "y",
    ]


async def test_upload_builds_profile_and_delete_cascades(
    client: AsyncClient, session: AsyncSession
) -> None:
    await seed_all(session, get_settings())
    token = _login(get_settings().admin_subject)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    r = await client.post(
        "/system/document/upload",
        headers=headers,
        files={"file": ("服务（Service）.md", DOC, "text/markdown")},
        data={"datasource_key": "default"},
    )
    assert r.status_code == 200
    doc_id = str(r.json()["doc_id"])
    row = (
        (
            await session.execute(
                text(
                    "SELECT title, profile_text, alias_keys, embedding IS NOT NULL AS has_vec"
                    " FROM rag.document_profiles WHERE document_id=:d"
                ),
                {"d": doc_id},
            )
        )
        .mappings()
        .one()
    )
    assert row["title"] == "服务（Service）"
    assert "Service 为 Pod" in row["profile_text"]
    assert "service" in row["alias_keys"]
    assert "endpointslice" not in row["alias_keys"]
    assert row["has_vec"] is False  # 测试无 agent embedding,降级空画像

    r = await client.delete(f"/system/document/documents/{doc_id}", headers=headers)
    assert r.status_code == 204
    count = (
        await session.execute(
            text("SELECT count(*) FROM rag.document_profiles WHERE document_id=:d"), {"d": doc_id}
        )
    ).scalar_one()
    assert count == 0


async def test_internal_retrieve_and_probe_return_plan(
    client: AsyncClient, session: AsyncSession
) -> None:
    await seed_all(session, get_settings())
    token = _login(get_settings().admin_subject)
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    r = await client.post(
        "/system/document/upload",
        headers=headers,
        files={"file": ("服务（Service）.md", DOC, "text/markdown")},
        data={"datasource_key": "default"},
    )
    assert r.status_code == 200
    internal = await client.post(
        "/internal/rag/retrieve",
        headers={"X-Internal-Token": "test-internal-token"},
        json={"tenant_key": "default", "question": "Service 更新哪个端点?"},
    )
    assert internal.status_code == 200
    plan = internal.json()["doc_plan"]
    assert plan["clauses"]
    assert plan["clauses"][0]["text"] == "Service 更新哪个端点?"
    assert plan["clauses"][0]["source"] == "exact"
    assert plan["clauses"][0]["title"] == "服务（Service）"

    probe = await client.get(
        "/system/document/retrieval-probe",
        headers=headers,
        params={"datasource_key": "default", "question": "Service 更新哪个端点?"},
    )
    assert probe.status_code == 200
    assert probe.json()["doc_plan"]["clauses"]

    # 无链接问句:内部响应不带 doc_plan 键(旧调用方形态)
    plain = await client.post(
        "/internal/rag/retrieve",
        headers={"X-Internal-Token": "test-internal-token"},
        json={"tenant_key": "default", "question": "天气怎么样"},
    )
    assert plain.status_code == 200
    assert "doc_plan" not in plain.json()


async def test_profile_backfill_failure_skipped() -> None:
    from kongming.rag.documents_service import build_document_profile_from_repo

    calls: list[str] = []

    class _Repo:
        async def list_chunks(self, **_kw: object) -> list[dict[str, object]]:
            raise RuntimeError("db down")

        async def rollback(self) -> None:
            calls.append("rollback")

    class _Embedder:
        async def embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.1] for _ in texts]

    # 画像回填失败只降级,不向上抛(导入作业已成功落库)
    await build_document_profile_from_repo(
        _Repo(),  # type: ignore[arg-type]
        _Embedder(),  # type: ignore[arg-type]
        tenant_id="t",
        datasource_key="default",
        doc_id="d",
        doc_name="x.md",
    )
    assert calls == ["rollback"]


async def test_entity_link_failure_returns_original_sequence() -> None:
    from kongming.rag.documents_link_resolution import apply_entity_links

    class _Repo:
        async def fetch_parents(self, **_kw: object) -> list[dict[str, object]]:
            raise RuntimeError("db down")

    class _Embedder:
        async def embed(self, texts: list[str]) -> list[list[float]]:
            raise AssertionError("不应走到向量化")

    # 链接异常与"无链接"成功路径同形态:原序返回、无计划
    ids, plan = await apply_entity_links(
        _Repo(),  # type: ignore[arg-type]
        _Embedder(),  # type: ignore[arg-type]
        tenant_id="t",
        datasource_key="default",
        clauses=["随便问问"],
        clause_vectors=[[0.2]],
        parent_ids=["p1", "p2"],
        top_k=1,
    )
    assert ids == ["p1"]
    assert plan is None


async def test_entity_link_applies_target_parent() -> None:
    from kongming.rag.documents_link_resolution import apply_entity_links

    class _Repo:
        async def fetch_parents(self, *, tenant_id: str, parent_ids: list[str]):
            return [{"id": "p1", "document_id": "svc"}]

        async def parents_for_documents(self, *, tenant_id: str, document_ids: list[str]):
            return [{"id": "p2", "document_id": "eps", "seq": 0, "content": "EndpointSlice"}]

        async def profile_aliases(self, *, tenant_id: str, datasource_key: str):
            return [
                {"document_id": "svc", "title": "服务（Service）", "alias_keys": ["service"]},
                {"document_id": "eps", "title": "EndpointSlice", "alias_keys": ["endpointslice"]},
            ]

        async def profile_candidates(self, **_kw):  # type: ignore[no-untyped-def]
            return [
                {
                    "document_id": "eps",
                    "title": "EndpointSlice",
                    "alias_keys": ["endpointslice"],
                    "score": 0.9,
                }
            ]

        async def recall_parents_vector_in_documents(self, **_kw):  # type: ignore[no-untyped-def]
            return [{"parent_id": "p2", "document_id": "eps"}]

    class _Embedder:
        async def embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.1] for _ in texts]

    ids, plan = await apply_entity_links(
        _Repo(),  # type: ignore[arg-type]
        _Embedder(),  # type: ignore[arg-type]
        tenant_id="t",
        datasource_key="default",
        clauses=["承载端点的对象"],
        clause_vectors=[[0.2]],
        parent_ids=["p1"],
        top_k=12,
    )
    assert ids == ["p1", "p2"]
    assert plan is not None
    clauses = plan["clauses"]
    assert isinstance(clauses, list)
    assert clauses[0]["applied"] is True  # type: ignore[index]


async def test_entity_link_appends_profile_anchor() -> None:
    from kongming.rag.documents_link_resolution import apply_entity_links

    parent_ids = ["p1"]

    class _Repo:
        async def fetch_parents(self, *, tenant_id: str, parent_ids: list[str]):
            return [{"id": "p1", "document_id": "svc"}]

        async def parents_for_documents(self, *, tenant_id: str, document_ids: list[str]):
            return [
                {"id": "p0", "document_id": "pod", "seq": 0, "content": "Pod"},
                {"id": "p9", "document_id": "pod", "seq": 1, "content": "Pod 存储"},
            ]

        async def profile_aliases(self, *, tenant_id: str, datasource_key: str):
            return [{"document_id": "pod", "title": "Pod", "alias_keys": ["pod"]}]

        async def profile_candidates(self, **_kw):  # type: ignore[no-untyped-def]
            return [
                {
                    "document_id": "pod",
                    "title": "Pod",
                    "alias_keys": ["pod"],
                    "score": 0.9,
                }
            ]

        async def recall_parents_vector_in_documents(
            self, **_kw: object
        ) -> list[dict[str, object]]:
            return []

    class _Embedder:
        async def embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.1] for _ in texts]

    ids, plan = await apply_entity_links(
        _Repo(),  # type: ignore[arg-type]
        _Embedder(),  # type: ignore[arg-type]
        tenant_id="t",
        datasource_key="default",
        clauses=["Pod 承载端点"],
        clause_vectors=[[0.2]],
        parent_ids=parent_ids,
        top_k=12,
    )
    assert ids == ["p1", "p0"]
    assert plan is not None
    clauses = plan["clauses"]
    assert isinstance(clauses, list)
    assert clauses[0]["applied"] is True  # type: ignore[index]


async def test_entity_link_graph_fallback_ranks_candidates_and_resolves_ties() -> None:
    """图回退选择词面最高候选,同分时保持文档标识决胜规则。"""
    repo = _GraphFallbackRepo()
    ids, plan = await _run_graph_fallback(repo)
    assert ids == ["p-service", "p-z"]
    assert repo.graph_parent_reads == [["graph-a", "graph-b", "graph-z"]]
    assert plan is not None
    graph_clause = _plan_clause(plan, 1)
    assert graph_clause["document_id"] == "graph-z"
    assert graph_clause["source"] == "graph"
    assert graph_clause["applied"] is True
    assert plan["rewritten_queries"] == [
        "Service overview? Service manual",
        "Which satellite handles blue green payload? Weak profile",
    ]


async def test_entity_link_graph_fallback_without_parent_keeps_original_sequence() -> None:
    """图目标没有父块时保留原父块序并标记链接未应用。"""
    repo = _GraphFallbackRepo()
    repo.graph_parents = {}
    ids, plan = await _run_graph_fallback(repo)
    assert ids == ["p-service"]
    unresolved_clause = _plan_clause(plan, 1)
    assert unresolved_clause["source"] == "profile"
    assert unresolved_clause["applied"] is False


async def test_entity_link_graph_fallback_read_error_returns_original_sequence() -> None:
    """图候选父块读取异常时返回原父块序且不返回计划。"""
    repo = _GraphFallbackRepo()
    repo.fail_graph_parent_read = True
    ids, plan = await _run_graph_fallback(repo)
    assert ids == ["p-service"]
    assert plan is None
    assert repo.graph_parent_reads == [["graph-a", "graph-b", "graph-z"]]


async def test_entity_link_graph_fallback_without_candidates_skips_parent_read() -> None:
    """链接图没有可解析目标时不额外读取父块。"""
    repo = _GraphFallbackRepo()
    repo.graph_links = []
    ids, plan = await _run_graph_fallback(repo)
    assert ids == ["p-service"]
    assert repo.graph_parent_reads == []
    unresolved_clause = _plan_clause(plan, 1)
    assert unresolved_clause["source"] == "profile"
    assert unresolved_clause["applied"] is False


def test_mentions_target_not_truncated_at_512() -> None:
    content = "x" * 600 + " EndpointSlice"
    assert mentions_target(content, "endpointslice")

"""召回剔除索引残留:图里已没有的表(删除/改名/分区子表)不占召回名额。"""
# pyright: reportPrivateUsage=false

from typing import Any, cast

from kongming.rag.cache import ContextCache
from kongming.rag.models import RECALL_TOP_K, KnowledgeEntry, RecallHit
from kongming.rag.schema_graph import GraphColumn, GraphTable, SchemaGraph, drop_unknown_hits
from kongming.rag.service import RagService

SCHEMA = "tenant_default"


def _graph(*, complete: bool = True) -> SchemaGraph:
    return SchemaGraph(
        tables=(
            GraphTable(
                schema_name=SCHEMA,
                table_name="orders",
                comment="订单",
                columns=(GraphColumn(name="id", data_type="integer"),),
                primary_key=("id",),
            ),
            GraphTable(
                schema_name=SCHEMA,
                table_name="customers",
                comment="客户",
                columns=(GraphColumn(name="id", data_type="integer"),),
                primary_key=("id",),
            ),
        ),
        foreign_keys=(),
        complete=complete,
    )


def _hit(schema: str, table: str, score: float) -> RecallHit:
    return RecallHit(schema_name=schema, table_name=table, score=score, source="vector")


def test_trusts_only_real_tables_in_covered_schemas() -> None:
    graph = _graph()
    assert graph.trusts((SCHEMA, "orders")) is True
    # 同 schema 的分区子表/已删表:图里没有,不可信
    assert graph.trusts((SCHEMA, "payment_p2007_01")) is False
    # 图管辖外的 schema 无从判断,保留
    assert graph.trusts(("tenant_other", "orders")) is True


def test_drop_unknown_hits_keeps_other_schemas() -> None:
    hits = [
        _hit(SCHEMA, "payment_p2007_01", 0.9),
        _hit(SCHEMA, "orders", 0.8),
        _hit("tenant_other", "orders", 0.7),
    ]
    assert drop_unknown_hits(hits, _graph()) == [hits[1], hits[2]]


class _Embedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2] for _ in texts]


class _Recall:
    """两路召回替身:记录每路拿到的名额,返回预置命中。"""

    def __init__(self) -> None:
        self.limits: list[tuple[str, int]] = []
        self.hits = {
            "vector": [_hit(SCHEMA, "payment_p2007_01", 0.9), _hit(SCHEMA, "orders", 0.8)],
            "fulltext": [_hit("tenant_other", "orders", 1.5)],
        }

    async def recall_vector(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        vector: list[float],
        visible_team_ids: tuple[str, ...] = (),
        limit: int = RECALL_TOP_K,
    ) -> list[RecallHit]:
        self.limits.append(("vector", limit))
        return self.hits["vector"]

    async def recall_fulltext(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        question: str,
        visible_team_ids: tuple[str, ...] = (),
        limit: int = RECALL_TOP_K,
    ) -> list[RecallHit]:
        self.limits.append(("fulltext", limit))
        return self.hits["fulltext"]

    async def recall_history(self, *_a: object, **_kw: object) -> list[object]:
        return []

    async def has_knowledge(self, *_a: object, **_kw: object) -> bool:
        return True

    async def fetch_entries(
        self, *, tenant_id: str, datasource_key: str, keys: list[tuple[str, str]], **_kw: object
    ) -> list[KnowledgeEntry]:
        return [
            KnowledgeEntry(
                id=str(index),
                tenant_id=tenant_id,
                datasource_key=datasource_key,
                schema_name=schema,
                table_name=table,
                table_comment="",
                columns_comment={},
                sample_queries=[],
                source_type="INTROSPECTION",
                updated_at=None,
            )
            for index, (schema, table) in enumerate(keys)
        ]


class _Tenant:
    async def tenant_id_by_key(self, tenant_key: str) -> str | None:
        return "tid-1"

    async def datasource_usable(self, datasource_key: str, tenant_id: str) -> bool:
        return True


class _Repo:
    def __init__(self) -> None:
        self.recall = _Recall()
        self.tenant = _Tenant()


class _Reader:
    def __init__(self, graph: SchemaGraph | None) -> None:
        self.graph = graph

    async def load(
        self, *, tenant_id: str, tenant_key: str, datasource_key: str
    ) -> SchemaGraph | None:
        return self.graph


def _service(graph: SchemaGraph | None, *, inject: bool = True) -> tuple[RagService, _Recall]:
    repo = _Repo()
    svc = RagService(
        repo,  # pyright: ignore[reportArgumentType]
        embedder=_Embedder(),  # pyright: ignore[reportArgumentType]
        cache=ContextCache(None),
        graph_reader=_Reader(graph) if inject else None,  # pyright: ignore[reportArgumentType]
    )
    return svc, repo.recall


async def _hint(svc: RagService) -> str:
    ctx = await svc.recall(tenant_key="default", datasource_key="default", question="订单")
    return ctx.schema_hint


async def test_stale_rows_do_not_take_recall_slots() -> None:
    """图可用:各路多取一倍,同 schema 的残留行被剔除,别的 schema 的命中保留。"""
    svc, recall = _service(_graph())
    hint = await _hint(svc)
    assert recall.limits == [("vector", RECALL_TOP_K * 2), ("fulltext", RECALL_TOP_K * 2)]
    assert "tenant_default.orders" in hint
    assert "tenant_other.orders" in hint
    assert "payment_p2007_01" not in hint


async def test_no_filter_without_reader_or_with_incomplete_graph() -> None:
    """未注入结构图读取或图不完整:名额与命中都保持原样。"""
    svc, recall = _service(None, inject=False)
    assert "payment_p2007_01" in await _hint(svc)
    assert recall.limits == [("vector", RECALL_TOP_K), ("fulltext", RECALL_TOP_K)]

    svc, recall = _service(_graph(complete=False))
    assert "payment_p2007_01" in await _hint(svc)
    assert recall.limits == [("vector", RECALL_TOP_K), ("fulltext", RECALL_TOP_K)]


async def test_probe_reports_filtered_hits() -> None:
    """召回试跑与生产召回同一口径:残留行不出现在试跑命中里。"""
    svc, _recall = _service(_graph())
    out: dict[str, Any] = await svc.recall_probe(
        tenant_key="default", datasource_key="default", question="订单"
    )
    names = [hit["table_name"] for hit in cast("list[dict[str, Any]]", out["vector"]["hits"])]
    assert names == ["orders"]

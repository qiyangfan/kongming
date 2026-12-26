"""document-rag 仓储组合门面:SqlDocumentRepo 对外形态保持不变。

实现按职责拆分:写路径 documents_repo_store.DocumentStoreRepo、
读与检索 documents_repo_query.DocumentQueryRepo、实体伴表
documents_repo_entities.DocumentEntityRepo、实体作业状态机
documents_repo_jobs.DocumentJobRepo;公共基座(会话/错误翻译)在
documents_repo_common。测试 monkeypatch 的常量与 helpers 经
documents_repo_constants 再导出,模块级单源不变。"""

from collections.abc import Collection, Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from kongming.config import DEFAULT_FULLTEXT_TS_CONFIG
from kongming.rag.document_imports import DocumentImportRepo
from kongming.rag.documents_repo_common import DocumentRepoBase
from kongming.rag.documents_repo_constants import (  # 再导出兼容旧引用与测试 monkeypatch
    ENTITY_SEED_MAX_DF_RATIO as ENTITY_SEED_MAX_DF_RATIO,
)
from kongming.rag.documents_repo_constants import ENTITY_SEED_MIN_DF as ENTITY_SEED_MIN_DF
from kongming.rag.documents_repo_constants import FALLBACK_MIN_SCORE as FALLBACK_MIN_SCORE
from kongming.rag.documents_repo_constants import JOB_DONE as JOB_DONE
from kongming.rag.documents_repo_constants import JOB_FAILED as JOB_FAILED
from kongming.rag.documents_repo_constants import JOB_QUEUED as JOB_QUEUED
from kongming.rag.documents_repo_constants import JOB_RUNNING as JOB_RUNNING
from kongming.rag.documents_repo_constants import PROFILE_ALIAS_LIMIT as PROFILE_ALIAS_LIMIT
from kongming.rag.documents_repo_constants import SEED_FETCH_MAX_ROWS as SEED_FETCH_MAX_ROWS
from kongming.rag.documents_repo_entities import DocumentEntityRepo
from kongming.rag.documents_repo_jobs import DocumentJobRepo
from kongming.rag.documents_repo_query import DocumentQueryRepo
from kongming.rag.documents_repo_store import DocumentStoreRepo


class SqlDocumentRepo(DocumentRepoBase):  # pylint: disable=too-many-public-methods  # 组合门面:文档写/读/检索/实体/作业仓储
    """文档域仓储门面;各职责委托给对应组件,方法签名与拆分前一致。"""

    def __init__(self, s: AsyncSession, ts_config: str = DEFAULT_FULLTEXT_TS_CONFIG) -> None:
        super().__init__(s, ts_config)
        # 导入作业状态机归 DocumentImportRepo(级联取消经它执行,不复写字面量)
        self._import_repo = DocumentImportRepo(s)
        self._store = DocumentStoreRepo(s, self._ts, self._import_repo)
        self._query = DocumentQueryRepo(s, self._ts)
        self._entities = DocumentEntityRepo(s, self._ts)
        self._jobs = DocumentJobRepo(s, self._ts)

    async def find_by_name(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        doc_name: str,
    ) -> dict[str, Any] | None:
        return await self._store.find_by_name(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            doc_name=doc_name,
        )

    async def replace_document(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        doc_name: str,
        content_hash: str,
        chunks: list[dict[str, object]],
        vectors: list[list[float] | None],
        pages: list[dict[str, object]] | None = None,
        parse_profile: str | None = None,
        parser_version: str | None = None,
        page_count: int | None = None,
    ) -> str:
        return await self._store.replace_document(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            doc_name=doc_name,
            content_hash=content_hash,
            chunks=chunks,
            vectors=vectors,
            pages=pages,
            parse_profile=parse_profile,
            parser_version=parser_version,
            page_count=page_count,
        )

    async def rebuild_links_for_document(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        document_id: str,
    ) -> int:
        return await self._store.rebuild_links_for_document(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_id=document_id,
        )

    async def upsert_profile(
        self,
        *,
        document_id: str,
        tenant_id: str,
        datasource_key: str,
        title: str,
        profile_text: str,
        alias_keys: list[str],
        embedding: list[float] | None,
    ) -> None:
        return await self._store.upsert_profile(
            document_id=document_id,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            title=title,
            profile_text=profile_text,
            alias_keys=alias_keys,
            embedding=embedding,
        )

    async def delete_document(self, *, doc_id: str, tenant_id: str) -> bool:
        return await self._store.delete_document(doc_id=doc_id, tenant_id=tenant_id)

    async def delete_by_datasource(self, *, tenant_id: str, datasource_key: str) -> None:
        return await self._store.delete_by_datasource(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
        )

    async def links_for_documents(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        document_ids: list[str],
    ) -> list[dict[str, Any]]:
        return await self._query.links_for_documents(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_ids=document_ids,
        )

    async def profile_aliases(self, *, tenant_id: str, datasource_key: str) -> list[dict[str, Any]]:
        return await self._query.profile_aliases(tenant_id=tenant_id, datasource_key=datasource_key)

    async def profile_candidates(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        vector: list[float],
        limit: int,
    ) -> list[dict[str, Any]]:
        return await self._query.profile_candidates(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            vector=vector,
            limit=limit,
        )

    async def profile_row(self, *, document_id: str, tenant_id: str) -> dict[str, Any] | None:
        return await self._query.profile_row(document_id=document_id, tenant_id=tenant_id)

    async def list_documents(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return await self._query.list_documents(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            limit=limit,
            offset=offset,
        )

    async def list_document_names(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
    ) -> list[dict[str, Any]]:
        return await self._query.list_document_names(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
        )

    async def list_chunks(
        self,
        *,
        doc_id: str,
        tenant_id: str,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return await self._query.list_chunks(
            doc_id=doc_id,
            tenant_id=tenant_id,
            limit=limit,
            offset=offset,
        )

    async def recall_children_vector(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        vector: list[float],
        top_k: int,
    ) -> list[dict[str, Any]]:
        return await self._query.recall_children_vector(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            vector=vector,
            top_k=top_k,
        )

    async def recall_children_fulltext(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        question: str,
        top_k: int,
    ) -> list[dict[str, Any]]:
        return await self._query.recall_children_fulltext(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            question=question,
            top_k=top_k,
        )

    async def parents_for_documents(
        self,
        *,
        tenant_id: str,
        document_ids: list[str],
    ) -> list[dict[str, Any]]:
        return await self._query.parents_for_documents(
            tenant_id=tenant_id,
            document_ids=document_ids,
        )

    async def fetch_parents(self, *, tenant_id: str, parent_ids: list[str]) -> list[dict[str, Any]]:
        return await self._query.fetch_parents(tenant_id=tenant_id, parent_ids=parent_ids)

    async def seed_sibling_child_ids(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        seed_ids: list[str],
        limit: int = 32,
    ) -> list[str]:
        return await self._query.seed_sibling_child_ids(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            seed_ids=seed_ids,
            limit=limit,
        )

    async def recall_parents_vector_in_documents(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        document_ids: list[str],
        vector: list[float],
        per_doc: int = 1,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        return await self._query.recall_parents_vector_in_documents(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_ids=document_ids,
            vector=vector,
            per_doc=per_doc,
            limit=limit,
        )

    async def fetch_contents_by_refs(self, *, tenant_id: str, refs: list[str]) -> dict[str, str]:
        return await self._query.fetch_contents_by_refs(tenant_id=tenant_id, refs=refs)

    async def fetch_child_texts(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        child_ids: list[str],
    ) -> dict[str, str]:
        return await self._query.fetch_child_texts(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            child_ids=child_ids,
        )

    async def replace_entities(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        document_id: str,
        rows: list[tuple[str, str, str, str]],
    ) -> int:
        return await self._entities.replace_entities(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_id=document_id,
            rows=rows,
        )

    async def fetch_doc_for_enrich(self, *, tenant_id: str, doc_id: str) -> dict[str, Any] | None:
        return await self._entities.fetch_doc_for_enrich(tenant_id=tenant_id, doc_id=doc_id)

    async def match_entity_names(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        question: str,
        limit: int,
    ) -> list[str]:
        return await self._entities.match_entity_names(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            question=question,
            limit=limit,
        )

    async def entity_index_ready(self, *, tenant_id: str, datasource_key: str) -> bool:
        return await self._entities.entity_index_ready(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
        )

    async def neighbor_children(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        seed_ids: list[str],
        entity_seed_max: int,
        limit: int,
        min_shared: int = 2,
        extra_names: Sequence[str] = (),
        question_norm: str = "",
    ) -> tuple[list[str], list[dict[str, Any]]]:
        return await self._entities.neighbor_children(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            seed_ids=seed_ids,
            entity_seed_max=entity_seed_max,
            limit=limit,
            min_shared=min_shared,
            extra_names=extra_names,
            question_norm=question_norm,
        )

    async def seed_parent_content(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        seed_ids: list[str],
    ) -> str | None:
        return await self._entities.seed_parent_content(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            seed_ids=seed_ids,
        )

    async def title_bridge_children(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        seed_ids: list[str],
        name: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        return await self._entities.title_bridge_children(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            seed_ids=seed_ids,
            name=name,
            limit=limit,
        )

    async def anchor_evidence_children(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        seed_ids: list[str],
        name: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        return await self._entities.anchor_evidence_children(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            seed_ids=seed_ids,
            name=name,
            limit=limit,
        )

    async def entity_coverage(self, *, tenant_id: str, datasource_key: str) -> dict[str, int]:
        return await self._entities.entity_coverage(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
        )

    async def count_entities(self, *, document_id: str) -> int:
        return await self._entities.count_entities(document_id=document_id)

    async def has_pending_entity_jobs(self, *, tenant_id: str, datasource_key: str) -> bool:
        return await self._jobs.has_pending_entity_jobs(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
        )

    async def enqueue_entity_job(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        document_id: str,
    ) -> None:
        return await self._jobs.enqueue_entity_job(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_id=document_id,
        )

    async def ensure_entity_job(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        document_id: str,
    ) -> None:
        return await self._jobs.ensure_entity_job(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_id=document_id,
        )

    async def clear_entity_job(self, *, document_id: str) -> None:
        return await self._jobs.clear_entity_job(document_id=document_id)

    async def claim_entity_job(self) -> dict[str, Any] | None:
        return await self._jobs.claim_entity_job()

    async def mark_entity_job_done(self, *, document_id: str, entities: int) -> None:
        return await self._jobs.mark_entity_job_done(document_id=document_id, entities=entities)

    async def mark_entity_job_retry(self, *, document_id: str, error: str) -> None:
        return await self._jobs.mark_entity_job_retry(document_id=document_id, error=error)

    async def mark_entity_job_failed(self, *, document_id: str, error: str) -> None:
        return await self._jobs.mark_entity_job_failed(document_id=document_id, error=error)

    async def recover_running_entity_jobs(self) -> int:
        return await self._jobs.recover_running_entity_jobs()

    async def reclaim_stale_entity_jobs(
        self,
        *,
        stale_minutes: int,
        live_ids: Collection[str] = (),
    ) -> int:
        return await self._jobs.reclaim_stale_entity_jobs(
            stale_minutes=stale_minutes,
            live_ids=live_ids,
        )


# mypy strict 开启 no_implicit_reexport:入口符号显式声明
__all__ = ["SqlDocumentRepo"]

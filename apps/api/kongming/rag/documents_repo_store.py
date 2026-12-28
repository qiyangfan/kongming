"""document-rag 仓储·写路径:documents/chunks/links/profiles 写入与删除。"""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.db import uuid7
from kongming.rag.catalog import vec_literal
from kongming.rag.doc_links import extract_document_links
from kongming.rag.document_imports import DocumentImportRepo
from kongming.rag.documents_repo_common import DocumentRepoBase
from kongming.rag.documents_repo_constants import (
    INSERT_DOCUMENT_SQL,
    ChunkWrite,
    DocWrite,
    chunk_insert_sql,
    chunk_params,
)
from kongming.rag.ports import DocumentConflict


class DocumentStoreRepo(DocumentRepoBase):  # pylint: disable=too-many-public-methods  # 文档写/删/画像写入仓储
    def __init__(self, s: AsyncSession, ts_config: str, import_repo: DocumentImportRepo) -> None:
        super().__init__(s, ts_config)
        # 数据源级联取消的导入作业状态机归 DocumentImportRepo,经构造注入
        self._import_repo = import_repo

    async def find_by_name(
        self, *, tenant_id: str, datasource_key: str, doc_name: str
    ) -> dict[str, Any] | None:
        row = (
            (
                await self._read(
                    text(
                        "SELECT id, content_hash, page_count, parse_profile, parser_version"
                        " FROM rag.documents"
                        " WHERE tenant_id=:t AND datasource_key=:d AND doc_name=:n"
                    ),
                    {"t": tenant_id, "d": datasource_key, "n": doc_name},
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else dict(row)

    async def _delete_existing_document(
        self, *, tenant_id: str, datasource_key: str, doc_name: str
    ) -> None:
        """同名文档存在则先删行(FK CASCADE 连带清旧块)。"""
        existing = await self.find_by_name(
            tenant_id=tenant_id, datasource_key=datasource_key, doc_name=doc_name
        )
        if existing is not None:
            await self._s.execute(
                text("DELETE FROM rag.documents WHERE id=:i"), {"i": str(existing["id"])}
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
        """同名覆盖式更新(先删后插;FK CASCADE 清旧块);tsv 全行写,向量仅 CHILD。

        pages 非空时同事务写 document_pages;page_count 缺省取 pages 长度。
        任何一步失败由调用方 rollback,旧文档/块/页面保持原状;同名唯一
        约束冲突在本方法内回滚并翻译成 DocumentConflict(领域语义,409)。
        """
        try:
            return await self._replace_document(
                DocWrite(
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
            )
        except IntegrityError:
            await self.rollback()  # 并发同名冲突:清掉半写事务,旧文档保持原状
            raise DocumentConflict(doc_name) from None

    async def _replace_document(self, write: DocWrite) -> str:
        """覆盖式写入的实际流程:删旧行→插文档行→插块,返回新文档 id。"""
        await self._delete_existing_document(
            tenant_id=write.tenant_id,
            datasource_key=write.datasource_key,
            doc_name=write.doc_name,
        )
        pages = write.pages or []
        doc: dict[str, object] = {
            "i": str(uuid7()),
            "t": write.tenant_id,
            "d": write.datasource_key,
            "n": write.doc_name,
            "h": write.content_hash,
            "bc": len(write.chunks),
            "pc": write.page_count if write.page_count is not None else len(pages),
            "pp": write.parse_profile,
            "pv": write.parser_version,
        }
        await self._s.execute(text(INSERT_DOCUMENT_SQL), doc)
        seq_to_id: dict[int, str] = {}
        for c in write.chunks:
            seq_to_id[int(str(c["seq"]))] = str(uuid7())
        await self._insert_chunks(ChunkWrite(doc=doc, seq_to_id=seq_to_id), write)
        await self._insert_pages(str(doc["i"]), pages)
        await self._insert_links(str(doc["i"]), write, seq_to_id)
        return str(doc["i"])

    async def _insert_links(
        self, document_id: str, write: DocWrite, seq_to_id: dict[int, str]
    ) -> None:
        """父块正文链接 → document_links(源文档/父块;目标按 key 查询期解析)。"""
        parents: list[tuple[str, str]] = []
        for chunk in write.chunks:
            if chunk["level"] == "PARENT":
                parent_id = seq_to_id.get(int(str(chunk["seq"])))
                if parent_id is not None:
                    parents.append((parent_id, str(chunk["content"])))
        await self._insert_link_rows(
            tenant_id=write.tenant_id,
            datasource_key=write.datasource_key,
            document_id=document_id,
            parents=parents,
        )

    async def _insert_link_rows(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        document_id: str,
        parents: list[tuple[str, str]],
    ) -> None:
        """(父块 id, 正文) → 链接行;同父块同 key 幂等。"""
        rows: list[dict[str, object]] = [
            {
                "i": str(uuid7()),
                "t": tenant_id,
                "d": datasource_key,
                "src": document_id,
                "parent": parent_id,
                "title": link["target_title"],
                "url": link["target_url"],
                "key": link["target_key"],
            }
            for parent_id, content in parents
            for link in extract_document_links(content)
        ]
        if not rows:
            return
        await self._s.execute(
            text(
                "INSERT INTO rag.document_links"
                " (id, tenant_id, datasource_key, source_document_id,"
                "  source_parent_id, target_title, target_url, target_key)"
                " VALUES (:i, :t, :d, :src, :parent, :title, :url, :key)"
            ),
            rows,
        )

    async def rebuild_links_for_document(
        self, *, tenant_id: str, datasource_key: str, document_id: str
    ) -> int:
        """存量文档链接重建(覆盖该文档源链接;返回参与重建的父块数)。"""
        rows = (
            (
                await self._read(
                    text(
                        "SELECT id, content FROM rag.document_chunks"
                        " WHERE document_id=:d AND tenant_id=:t AND chunk_level='PARENT'"
                    ),
                    {"d": document_id, "t": tenant_id},
                )
            )
            .mappings()
            .all()
        )
        await self._s.execute(
            text("DELETE FROM rag.document_links WHERE source_document_id=:d AND tenant_id=:t"),
            {"d": document_id, "t": tenant_id},
        )
        parents = [(str(r["id"]), str(r["content"])) for r in rows]
        await self._insert_link_rows(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            document_id=document_id,
            parents=parents,
        )
        return len(parents)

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
        """覆盖式写文档画像(随文档 FK 级联);向量失败允许空值。"""
        await self._s.execute(
            text(
                "INSERT INTO rag.document_profiles"
                " (document_id, tenant_id, datasource_key, title, profile_text,"
                "  alias_keys, embedding, updated_at)"
                " VALUES (:doc, :t, :d, :title, :text, CAST(:aliases AS text[]),"
                "         CAST(:vec AS halfvec), now())"
                " ON CONFLICT (document_id) DO UPDATE SET"
                "  tenant_id=EXCLUDED.tenant_id, datasource_key=EXCLUDED.datasource_key,"
                "  title=EXCLUDED.title, profile_text=EXCLUDED.profile_text,"
                "  alias_keys=EXCLUDED.alias_keys, embedding=EXCLUDED.embedding,"
                "  updated_at=now()"
            ),
            {
                "doc": document_id,
                "t": tenant_id,
                "d": datasource_key,
                "title": title[:200],
                "text": profile_text,
                "aliases": alias_keys,
                "vec": vec_literal(embedding) if embedding else None,
            },
        )

    async def _insert_pages(self, document_id: str, pages: list[dict[str, object]]) -> None:
        """页面行同事务写入(仅在整份文档成功后调用)。"""
        for page in pages:
            await self._s.execute(
                text(
                    "INSERT INTO rag.document_pages"
                    " (id, document_id, job_id, page_no, parser, status,"
                    "  layout_json, confidence, source_sha)"
                    " VALUES (:i, :doc, :job, :no, :parser, :status,"
                    "         CAST(:layout AS jsonb), :confidence, :sha)"
                ),
                {
                    "i": str(uuid7()),
                    "doc": document_id,
                    "job": page["job_id"],
                    "no": int(str(page["page_no"])),
                    "parser": page["parser"],
                    "status": page.get("status", "SUCCEEDED"),
                    "layout": json.dumps(page.get("layout_json") or {}, ensure_ascii=False),
                    "confidence": page.get("confidence"),
                    "sha": page.get("source_sha"),
                },
            )

    async def _insert_chunks(self, ctx: ChunkWrite, write: DocWrite) -> None:
        """按落库序逐块插入;子块依次取 vectors 中同序的向量。"""
        vi = 0  # vectors 与 CHILD 块同序
        params: list[dict[str, Any]] = []
        for c in write.chunks:
            vec = None
            if c["level"] == "CHILD":
                vec = write.vectors[vi] if vi < len(write.vectors) else None
                vi += 1
            params.append(chunk_params(c, ctx, vec))
        if params:
            # 批量插入:大文档逐块一次往返会到数千次
            await self._s.execute(text(chunk_insert_sql(self._ts)), params)

    async def delete_document(
        self, *, doc_id: str, tenant_id: str, datasource_key: str | None = None
    ) -> bool:
        sql = "DELETE FROM rag.documents WHERE id=:i AND tenant_id=:t"
        params: dict[str, object] = {"i": doc_id, "t": tenant_id}
        if datasource_key is not None:
            sql += " AND datasource_key=:d"
            params["d"] = datasource_key
        hit = (await self._s.execute(text(sql + " RETURNING id"), params)).scalar_one_or_none()
        return hit is not None

    async def delete_by_datasource(self, *, tenant_id: str, datasource_key: str) -> None:
        """数据源删除级联:活动导入收敛取消,文档级联块/页面与实体。

        作业行保留供审计与源文件保留期清理(删行会让源文件失去清理依据);
        导入作业状态机归 DocumentImportRepo,不在本仓储复写其字面量。"""
        await self._import_repo.cancel_active_for_datasource(
            tenant_id=tenant_id, datasource_key=datasource_key
        )
        await self._s.execute(
            text("DELETE FROM rag.documents WHERE tenant_id=:t AND datasource_key=:d"),
            {"t": tenant_id, "d": datasource_key},
        )

    # ── 检索(small-to-big) ──

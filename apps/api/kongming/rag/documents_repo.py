"""document-rag 仓储:rag.documents / rag.document_chunks SQL。"""

# pylint: disable=too-many-lines  # 文档/画像/链接仓储单点;拆分随能力域重构

import json
import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.config import DEFAULT_FULLTEXT_TS_CONFIG, validated_fulltext_ts_config
from kongming.db import uuid7
from kongming.rag.catalog import vec_literal
from kongming.rag.chunker import index_text
from kongming.rag.doc_links import extract_document_links
from kongming.rag.entity_roles import ANCHOR_ROLES, is_bridgeable_anchor, role_weight_case

_log = logging.getLogger(__name__)

_ENTITY_SEED_MAX_DF_RATIO = 0.25  # 锚点角色实体跨文档 df 上限(泛化实体不桥接)
# df 阈值下限:跨文档桥接的最小形态是 df=2,语料不足 8 份时比例阈值会低于 2,
# 锚点全被剔除、图路径恒空却仍报「已启用」;下限保证小语料也按最小形态放行
_ENTITY_SEED_MIN_DF = 2
# 画像别名整表读的上限(检索热路径每查询都读;超限只影响精确别名链接的覆盖)
_PROFILE_ALIAS_LIMIT = 5000
# 种子分页取数的行数上限(防极端语料把查询拖长)
_SEED_FETCH_MAX_ROWS = 2000
# 抽取失败重试的退避基数(秒):第 n 次重试前需等待 n×基数,避免限流时连打
_ENTITY_RETRY_BACKOFF_SECONDS = 30

_INSERT_DOCUMENT = (
    "INSERT INTO rag.documents"
    " (id, tenant_id, datasource_key, doc_name, content_hash, block_count,"
    "  page_count, parse_profile, parser_version)"
    " VALUES (:i, :t, :d, :n, :h, :bc, :pc, :pp, :pv)"
)

# 兜底轮得分下限:部分命中实测 ≈1e-20,全词命中 ≈0.1,阈值取两者之间数量级
_FALLBACK_MIN_SCORE = 1e-9


def _chunk_insert_sql(ts_config: str) -> str:
    """块插入语句;{ts_config} 为白名单校验后的配置名(标识符无法绑定参数)。

    tsv 用索引文本(文档名+块正文)构造,content 列存原文;向量仅子块携带。"""
    # S608 豁免:{ts_config} 为白名单校验后的配置名,其余全部绑定参数
    return (
        "INSERT INTO rag.document_chunks"  # noqa: S608
        " (id, document_id, tenant_id, datasource_key, chunk_level,"
        "  parent_id, seq, source_ref, content, tsv, embedding,"
        "  page_start, page_end, block_seq)"
        " VALUES (:i, :doc, :t, :d, :lv, :pid, :seq, :ref, :content,"
        f"  to_tsvector('{ts_config}', :idx), CAST(:vec AS halfvec),"
        "  :ps, :pe, :bs)"
    )


@dataclass(frozen=True)
class _DocWrite:
    """一次覆盖式写入的全部入参(块级上下文由其派生)。"""

    tenant_id: str
    datasource_key: str
    doc_name: str
    content_hash: str
    chunks: list[dict[str, object]]
    vectors: list[list[float] | None]
    pages: list[dict[str, object]] | None = None
    parse_profile: str | None = None
    parser_version: str | None = None
    page_count: int | None = None


@dataclass(frozen=True)
class _ChunkWrite:
    """一次文档写入的块级公共上下文(插入参数与块 id 映射共用)。"""

    doc: dict[str, object]
    seq_to_id: dict[int, str]


def _chunk_params(
    chunk: dict[str, object], ctx: _ChunkWrite, vec: list[float] | None
) -> dict[str, object]:
    """单块插入语句的绑定参数;父块 id 由父块序号经映射取得,顶层块为空。

    idx=索引文本(文档名+块正文),仅用于 tsv;content 绑定原文。"""
    parent_seq = chunk["parent_seq"]
    content = str(chunk["content"])
    return {
        "i": ctx.seq_to_id[int(str(chunk["seq"]))],
        "doc": ctx.doc["i"],
        "t": ctx.doc["t"],
        "d": ctx.doc["d"],
        "lv": chunk["level"],
        "pid": ctx.seq_to_id.get(int(str(parent_seq))) if parent_seq is not None else None,
        "seq": int(str(chunk["seq"])),
        "ref": chunk["source_ref"],
        "content": content,
        "idx": index_text(str(ctx.doc["n"]), content),
        "vec": vec_literal(vec) if vec else None,
        "ps": chunk.get("page_start"),
        "pe": chunk.get("page_end"),
        "bs": chunk.get("block_seq"),
    }


class SqlDocumentRepo:  # pylint: disable=too-many-public-methods  # 文档写/读/检索仓储单源
    def __init__(self, s: AsyncSession, ts_config: str = DEFAULT_FULLTEXT_TS_CONFIG) -> None:
        self._s = s
        # 全文分词配置:白名单校验 fail-fast,组合根注入部署值(缺省 simple)。
        # 文档写入(replace_document 的 tsv)与检索(recall_children_fulltext)
        # 共用同一注入值——同库不允许两种分词形态并存
        self._ts = validated_fulltext_ts_config(ts_config)

    async def commit(self) -> None:
        await self._s.commit()

    async def rollback(self) -> None:
        await self._s.rollback()

    async def find_by_name(
        self, *, tenant_id: str, datasource_key: str, doc_name: str
    ) -> dict[str, Any] | None:
        row = (
            (
                await self._s.execute(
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
        任何一步失败由调用方 rollback,旧文档/块/页面保持原状。
        """
        return await self._replace_document(
            _DocWrite(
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

    async def _replace_document(self, write: _DocWrite) -> str:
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
        await self._s.execute(text(_INSERT_DOCUMENT), doc)
        seq_to_id: dict[int, str] = {}
        for c in write.chunks:
            seq_to_id[int(str(c["seq"]))] = str(uuid7())
        await self._insert_chunks(_ChunkWrite(doc=doc, seq_to_id=seq_to_id), write)
        await self._insert_pages(str(doc["i"]), pages)
        await self._insert_links(str(doc["i"]), write, seq_to_id)
        return str(doc["i"])

    async def _insert_links(
        self, document_id: str, write: _DocWrite, seq_to_id: dict[int, str]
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
                await self._s.execute(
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

    async def links_for_documents(
        self, *, tenant_id: str, datasource_key: str, document_ids: list[str]
    ) -> list[dict[str, Any]]:
        """源文档的链接行(查询期按 target_key 解析目标文档)。"""
        if not document_ids:
            return []
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT source_document_id, source_parent_id,"
                        "       target_title, target_url, target_key"
                        " FROM rag.document_links"
                        " WHERE tenant_id=:t AND datasource_key=:d"
                        "   AND source_document_id = ANY(:ids)"
                        " ORDER BY source_parent_id, target_key"
                    ),
                    {"t": tenant_id, "d": datasource_key, "ids": document_ids},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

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

    async def profile_aliases(self, *, tenant_id: str, datasource_key: str) -> list[dict[str, Any]]:
        """当前租户/数据源的画像别名集(实体链接精确匹配输入)。

        整表读有上限(检索热路径每查询都读);按 document_id 倒序取最新的
        _PROFILE_ALIAS_LIMIT 行,超限截断并告警——升序会让新增文档的别名被静默丢弃。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT document_id, title, alias_keys"
                        " FROM rag.document_profiles"
                        " WHERE tenant_id=:t AND datasource_key=:d"
                        "   AND alias_keys IS NOT NULL AND cardinality(alias_keys) > 0"
                        " ORDER BY document_id DESC"
                        " LIMIT :limit"
                    ),
                    {
                        "t": tenant_id,
                        "d": datasource_key,
                        "limit": _PROFILE_ALIAS_LIMIT + 1,
                    },
                )
            )
            .mappings()
            .all()
        )
        if len(rows) > _PROFILE_ALIAS_LIMIT:
            _log.warning(
                "画像别名超出整表读上限(limit=%d),仅保留最新文档的别名", _PROFILE_ALIAS_LIMIT
            )
            rows = rows[:_PROFILE_ALIAS_LIMIT]
        return [dict(r) for r in rows]

    async def profile_candidates(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        vector: list[float],
        limit: int,
    ) -> list[dict[str, Any]]:
        """画像向量近邻(余弦相似度;无向量画像不参与)。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT document_id, title, alias_keys,"
                        " 1 - (embedding <=> CAST(:vec AS halfvec)) AS score"
                        " FROM rag.document_profiles"
                        " WHERE tenant_id=:t AND datasource_key=:d AND embedding IS NOT NULL"
                        " ORDER BY embedding <=> CAST(:vec AS halfvec) LIMIT :k"
                    ),
                    {
                        "t": tenant_id,
                        "d": datasource_key,
                        "vec": vec_literal(vector),
                        "k": limit,
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def profile_row(self, *, document_id: str, tenant_id: str) -> dict[str, Any] | None:
        """单文档画像行(回填/测试核对;缺失返回 None)。"""
        row = (
            (
                await self._s.execute(
                    text(
                        "SELECT document_id, title, profile_text, alias_keys,"
                        " embedding IS NOT NULL AS has_embedding, updated_at"
                        " FROM rag.document_profiles"
                        " WHERE document_id=:doc AND tenant_id=:t"
                    ),
                    {"doc": document_id, "t": tenant_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else dict(row)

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

    async def _insert_chunks(self, ctx: _ChunkWrite, write: _DocWrite) -> None:
        """按落库序逐块插入;子块依次取 vectors 中同序的向量。"""
        vi = 0  # vectors 与 CHILD 块同序
        params: list[dict[str, Any]] = []
        for c in write.chunks:
            vec = None
            if c["level"] == "CHILD":
                vec = write.vectors[vi] if vi < len(write.vectors) else None
                vi += 1
            params.append(_chunk_params(c, ctx, vec))
        if params:
            # 批量插入:大文档逐块一次往返会到数千次
            await self._s.execute(text(_chunk_insert_sql(self._ts)), params)

    async def list_documents(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """租户+数据源下的文档行(按更新时间倒序,id 兜底定序)。

        limit 缺省不限(内部召回/回填要全量);对外列表端点传上限以约束响应体积。
        """
        sql = (
            "SELECT id, doc_name, block_count, page_count, parse_profile,"
            "       content_hash, updated_at"
            " FROM rag.documents WHERE tenant_id=:t AND datasource_key=:d"
            " ORDER BY updated_at DESC, id DESC"
        )
        params: dict[str, object] = {"t": tenant_id, "d": datasource_key}
        if limit is not None:
            sql += " LIMIT :l OFFSET :o"
            params["l"] = limit
            params["o"] = offset
        rows = (await self._s.execute(text(sql), params)).mappings().all()
        return [dict(r) for r in rows]

    async def list_document_names(
        self, *, tenant_id: str, datasource_key: str
    ) -> list[dict[str, Any]]:
        """租户+数据源下的文档 id/名称(提及桥接与链接桥接的轻量读取)。

        只取两列,避免检索热路径为了标题匹配回传整行元数据;语义与
        list_documents 的未分页形态一致,按更新时间倒序。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, doc_name FROM rag.documents"
                        " WHERE tenant_id=:t AND datasource_key=:d"
                        " ORDER BY updated_at DESC, id DESC"
                    ),
                    {"t": tenant_id, "d": datasource_key},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def delete_document(self, *, doc_id: str, tenant_id: str) -> bool:
        hit = (
            await self._s.execute(
                text("DELETE FROM rag.documents WHERE id=:i AND tenant_id=:t RETURNING id"),
                {"i": doc_id, "t": tenant_id},
            )
        ).scalar_one_or_none()
        return hit is not None

    async def list_chunks(
        self, *, doc_id: str, tenant_id: str, limit: int | None = None, offset: int = 0
    ) -> list[dict[str, Any]]:
        """文档全部块(按 seq 升序);limit 缺省不限,对外端点传上限以约束响应体积。"""
        sql = (
            "SELECT id, chunk_level, seq, source_ref, content,"
            "       embedding IS NOT NULL AS has_embedding"
            " FROM rag.document_chunks WHERE document_id=:i AND tenant_id=:t"
            " ORDER BY seq"
        )
        params: dict[str, object] = {"i": doc_id, "t": tenant_id}
        if limit is not None:
            sql += " LIMIT :l OFFSET :o"
            params["l"] = limit
            params["o"] = offset
        rows = (await self._s.execute(text(sql), params)).mappings().all()
        return [dict(r) for r in rows]

    async def delete_by_datasource(self, *, tenant_id: str, datasource_key: str) -> None:
        """数据源删除级联:活动导入收敛取消,文档级联块/页面与实体。

        作业行保留供审计与源文件保留期清理(删行会让源文件失去清理依据)。
        """
        await self._s.execute(
            text(
                "UPDATE rag.document_import_jobs"
                " SET status='CANCELLED', error_code='DATASOURCE_DELETED',"
                "     error_message='数据源已删除', finished_at=now(), updated_at=now()"
                " WHERE tenant_id=:t AND datasource_key=:d"
                "   AND status IN ('QUEUED','RUNNING')"
            ),
            {"t": tenant_id, "d": datasource_key},
        )
        await self._s.execute(
            text("DELETE FROM rag.documents WHERE tenant_id=:t AND datasource_key=:d"),
            {"t": tenant_id, "d": datasource_key},
        )

    # ── 检索(small-to-big) ──

    async def recall_children_vector(
        self, *, tenant_id: str, datasource_key: str, vector: list[float], top_k: int
    ) -> list[dict[str, Any]]:
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, parent_id, source_ref,"
                        " embedding <=> CAST(:vec AS halfvec) AS score"
                        " FROM rag.document_chunks"
                        " WHERE tenant_id=:t AND datasource_key=:d AND chunk_level='CHILD'"
                        "   AND embedding IS NOT NULL"
                        " ORDER BY embedding <=> CAST(:vec AS halfvec) LIMIT :k"
                    ),
                    {"t": tenant_id, "d": datasource_key, "vec": vec_literal(vector), "k": top_k},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    @property
    def _ft_and_pred(self) -> str:
        """AND 轮谓词:全词条匹配。"""
        return f"   AND tsv @@ plainto_tsquery('{self._ts}', :q)"

    @property
    def _ft_or_pred(self) -> str:
        """内容词兜底轮谓词:任一词条命中(词条限 length >= 2,
        滤掉单字虚词);外部文本不进 to_tsquery 语法位。"""
        return (
            "   AND EXISTS (SELECT 1 FROM"  # noqa: S608  # {self._ts} 白名单校验配置名(同上豁免)
            f" unnest(tsvector_to_array(to_tsvector('{self._ts}', :q))) AS tok"
            " WHERE length(tok) >= 2"
            f"   AND tsv @@ plainto_tsquery('{self._ts}', tok))"
        )

    async def _children_fulltext_rows(
        self,
        *,
        predicate: str,
        tenant_id: str,
        datasource_key: str,
        question: str,
        top_k: int,
    ) -> list[dict[str, Any]]:
        """共享 SELECT 主体(相关度排序;仅匹配谓词随轮次变化)。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        # S608 豁免:{self._ts} 为白名单校验后的配置名
                        # (标识符无法绑定参数),谓词为类内常量形态,
                        # 其余全部绑定参数
                        "SELECT id, parent_id, source_ref,"  # noqa: S608
                        # 原生分随行返回(主检索不消费,试跑逐路展示)
                        f" ts_rank(tsv, plainto_tsquery('{self._ts}', :q)) AS score"
                        " FROM rag.document_chunks"
                        " WHERE tenant_id=:t AND datasource_key=:d AND chunk_level='CHILD'"
                        f"{predicate}"
                        # 相关度排序;分词配置与写入侧同源,
                        # 兜底轮沿用同量纲 ts_rank
                        f" ORDER BY ts_rank(tsv, plainto_tsquery('{self._ts}', :q)) DESC"
                        " LIMIT :k"
                    ),
                    {"t": tenant_id, "d": datasource_key, "q": question, "k": top_k},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def recall_children_fulltext(
        self, *, tenant_id: str, datasource_key: str, question: str, top_k: int
    ) -> list[dict[str, Any]]:
        """查询语义「AND 优先、内容词兜底」:全词条 AND 零命中才落内容词
        (length >= 2)兜底轮。兜底谓词只要求任一内容词命中,而计分沿用全问句
        ts_rank——缺词命中恒为部分计量级(实测 ≈1e-20,全词命中 ≈0.1),
        名次无意义,低于 _FALLBACK_MIN_SCORE 的兜底命中不进入融合。"""
        and_rows = await self._children_fulltext_rows(
            predicate=self._ft_and_pred,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            question=question,
            top_k=top_k,
        )
        if and_rows:
            return and_rows
        or_rows = await self._children_fulltext_rows(
            predicate=self._ft_or_pred,
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            question=question,
            top_k=top_k,
        )
        return [row for row in or_rows if float(row.get("score") or 0.0) >= _FALLBACK_MIN_SCORE]

    async def parents_for_documents(
        self, *, tenant_id: str, document_ids: list[str]
    ) -> list[dict[str, Any]]:
        """目标文档的全部父块(id/seq/正文),供链接目标内候选打分。"""
        if not document_ids:
            return []
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, document_id, seq, content"
                        " FROM rag.document_chunks"
                        " WHERE tenant_id=:t AND document_id = ANY(:ids)"
                        "   AND chunk_level='PARENT'"
                        " ORDER BY document_id, seq"
                    ),
                    {"t": tenant_id, "ids": document_ids},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def fetch_parents(self, *, tenant_id: str, parent_ids: list[str]) -> list[dict[str, Any]]:
        if not parent_ids:
            return []
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, document_id, seq, source_ref, content"
                        " FROM rag.document_chunks"
                        " WHERE id = ANY(:ids) AND tenant_id=:t AND chunk_level='PARENT'"
                    ),
                    {"ids": parent_ids, "t": tenant_id},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def seed_sibling_child_ids(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        seed_ids: list[str],
        limit: int = 32,
    ) -> list[str]:
        """种子命中子块的同父块兄弟子块(让种子父块的完整证据都参与锚点选择)。

        单个子块命中可能只覆盖父块的一句话;桥接键可能在同父块的另一个子块里,
        因此种子实体读取以父块为单位,而不是仅命中子块。"""
        if not seed_ids:
            return []
        # DISTINCT 去重:多个命中子块同属一个父块时,兄弟 join 会成倍重复,
        # 不去重会撑大种子计数并在 LIMIT 内挤掉其他唯一兄弟
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT DISTINCT sibling.id, sibling.seq"
                        " FROM rag.document_chunks hit"
                        " JOIN rag.document_chunks sibling"
                        "   ON sibling.parent_id = hit.parent_id"
                        " WHERE hit.tenant_id=:t AND hit.datasource_key=:d"
                        "   AND hit.id = ANY(:ids) AND sibling.chunk_level='CHILD'"
                        "   AND sibling.tenant_id=:t AND sibling.datasource_key=:d"
                        " ORDER BY sibling.seq LIMIT :limit"
                    ),
                    {
                        "t": tenant_id,
                        "d": datasource_key,
                        "ids": seed_ids,
                        "limit": limit,
                    },
                )
            )
            .scalars()
            .all()
        )
        return [str(row) for row in rows]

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
        """在指定文档内按子块向量取父块邻域(每文档 per_doc 个)。

        仅用于已命中文档的父块扩展;文档集合由调用方从命中父块派生,
        不接受用户文档名/表名,租户与数据源双过滤仍在 SQL 内。
        """
        if not document_ids or per_doc <= 0 or limit <= 0:
            return []
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT parent_id, document_id, distance FROM ("
                        " SELECT c.parent_id, c.document_id,"
                        "  c.embedding <=> CAST(:vec AS halfvec) AS distance,"
                        "  row_number() OVER (PARTITION BY c.document_id"
                        "    ORDER BY c.embedding <=> CAST(:vec AS halfvec)) AS rn"
                        " FROM rag.document_chunks c"
                        " WHERE c.tenant_id=:t AND c.datasource_key=:d"
                        "   AND c.chunk_level='CHILD'"
                        "   AND c.document_id = ANY(:docs)"
                        "   AND c.embedding IS NOT NULL"
                        ") ranked WHERE rn <= :per_doc"
                        " ORDER BY distance ASC, parent_id ASC LIMIT :limit"
                    ),
                    {
                        "t": tenant_id,
                        "d": datasource_key,
                        "docs": document_ids,
                        "vec": vec_literal(vector),
                        "per_doc": per_doc,
                        "limit": limit,
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    # ── 文档实体伴表(事件-实体检索扩展;缺省关,未启用零行) ──

    async def replace_entities(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        document_id: str,
        rows: list[tuple[str, str, str, str]],
    ) -> int:
        """文档实体覆盖式重建(先清后插;返回落库行数)。

        rows=(chunk_id, name, name_normalized, role);调用方负责 commit。
        实体名 tsv 与分块 tsv 同一部署分词配置(写读同源,单配置单源)。"""
        await self._s.execute(
            text("DELETE FROM rag.document_chunk_entities WHERE document_id=:d"),
            {"d": document_id},
        )
        if not rows:
            return 0
        result = await self._s.execute(
            text(
                # S608 豁免:{self._ts} 为白名单校验后的配置名
                "INSERT INTO rag.document_chunk_entities"  # noqa: S608
                " (id, document_id, chunk_id, tenant_id, datasource_key,"
                "  name, name_normalized, role, name_tsv)"
                " VALUES (:i, :d, :c, :t, :k, :n, :nn, :r,"
                f"  to_tsvector('{self._ts}', CAST(:nn AS varchar)))"
                " ON CONFLICT (chunk_id, name_normalized) DO NOTHING"
            ),
            [
                {
                    "i": str(uuid7()),
                    "d": document_id,
                    "c": chunk_id,
                    "t": tenant_id,
                    "k": datasource_key,
                    "n": name,
                    "nn": norm,
                    "r": role,
                }
                for chunk_id, name, norm, role in rows
            ],
        )
        # 返回实际落库行数:ON CONFLICT DO NOTHING 会丢同块同名行,不能用 len(rows)
        return int(getattr(result, "rowcount", 0) or 0)

    async def fetch_doc_for_enrich(self, *, tenant_id: str, doc_id: str) -> dict[str, Any] | None:
        """文档行 + 全部块(enrich 抽取输入;块按 seq 序)。租户收敛,他租户 404 同形。"""
        doc = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, doc_name, datasource_key FROM rag.documents"
                        " WHERE id=:i AND tenant_id=:t"
                    ),
                    {"i": doc_id, "t": tenant_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        if doc is None:
            return None
        chunks = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, chunk_level, parent_id, seq, content"
                        " FROM rag.document_chunks WHERE document_id=:d ORDER BY seq"
                    ),
                    {"d": doc_id},
                )
            )
            .mappings()
            .all()
        )
        return {"doc": dict(doc), "chunks": [dict(c) for c in chunks]}

    async def match_entity_names(
        self, *, tenant_id: str, datasource_key: str, question: str, limit: int
    ) -> list[str]:
        """词法兜底:问句词条(length≥2)任一命中实体规范化名(写读同分词配置)。

        OR 语义(逐词条 plainto)——整句 plainto 的 AND 语义会被中文长段
        压制(098 基线同款已知形态),实体名匹配按内容词兜底同款习语。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        # S608 豁免:{self._ts} 为白名单校验后的配置名
                        "SELECT DISTINCT name_normalized FROM rag.document_chunk_entities"  # noqa: S608
                        " WHERE tenant_id=:t AND datasource_key=:d"
                        "   AND EXISTS (SELECT 1 FROM"
                        f"   unnest(tsvector_to_array(to_tsvector('{self._ts}', :q))) AS tok"
                        "    WHERE length(tok) >= 2"
                        f"      AND name_tsv @@ plainto_tsquery('{self._ts}', tok))"
                        " ORDER BY name_normalized ASC"
                        " LIMIT :limit"
                    ),
                    {"t": tenant_id, "d": datasource_key, "q": question, "limit": limit},
                )
            )
            .mappings()
            .all()
        )
        return [str(r["name_normalized"]) for r in rows]

    async def entity_index_ready(self, *, tenant_id: str, datasource_key: str) -> bool:
        """实体索引就绪:已有角色锚点且无排队/执行中的抽取作业。

        作业未清空时图路径停用,避免用部分索引做跨文档桥接。"""
        value = (
            await self._s.execute(
                text(
                    "SELECT EXISTS ("
                    " SELECT 1 FROM rag.document_chunk_entities"
                    " WHERE tenant_id=:t AND datasource_key=:d AND role = ANY(:roles)"
                    ") AND NOT EXISTS ("
                    " SELECT 1 FROM rag.document_entity_jobs"
                    " WHERE tenant_id=:t AND datasource_key=:d"
                    "   AND status IN ('QUEUED','RUNNING')"
                    ")"
                ),
                {"t": tenant_id, "d": datasource_key, "roles": list(ANCHOR_ROLES)},
            )
        ).scalar_one()
        return bool(value)

    # ── 文档实体抽取作业(上传/导入登记,后台 worker 领取) ──

    async def has_pending_entity_jobs(self, *, tenant_id: str, datasource_key: str) -> bool:
        """该数据源是否有排队或执行中的抽取作业(索引仍在构建的判据)。"""
        value = (
            await self._s.execute(
                text(
                    "SELECT EXISTS ("
                    " SELECT 1 FROM rag.document_entity_jobs"
                    " WHERE tenant_id=:t AND datasource_key=:d"
                    "   AND status IN ('QUEUED','RUNNING')"
                    ")"
                ),
                {"t": tenant_id, "d": datasource_key},
            )
        ).scalar_one()
        return bool(value)

    async def enqueue_entity_job(
        self, *, tenant_id: str, datasource_key: str, document_id: str
    ) -> None:
        """在保存点内登记或重置文档抽取作业(与文档写入同事务,失败不毁主写入)。

        覆盖式写入会换新 document_id,冲突分支实际不可达;保留它只为防御
        「对同一 document_id 重登记」,且不会把 RUNNING 作业打回 QUEUED。
        作业行随文档级联删除。调用方负责 commit。"""
        async with self._s.begin_nested():
            await self._s.execute(
                text(
                    "INSERT INTO rag.document_entity_jobs"
                    " (document_id, tenant_id, datasource_key)"
                    " VALUES (:d, :t, :k)"
                    " ON CONFLICT (document_id) DO UPDATE SET"
                    "  status='QUEUED', attempts=0, entities=0, error=NULL,"
                    "  updated_at=now(), finished_at=NULL"
                    # 覆盖式写入后 document_id 必变,冲突分支仅为防御:不得把正在跑的
                    # 作业打回 QUEUED(会造成重复抽取并绕过重试上限)
                    " WHERE rag.document_entity_jobs.status <> 'RUNNING'"
                ),
                {"d": document_id, "t": tenant_id, "k": datasource_key},
            )

    async def ensure_entity_job(
        self, *, tenant_id: str, datasource_key: str, document_id: str
    ) -> None:
        """幂等补登记:仅当该数据源整体还没有实体行、且本文档无作业行时登记。

        用于幂等跳过的重复上传/导入:抽取端点晚于首次入库开启时,这些文档此前
        不会留下作业行、永远不会被后台抽取。数据源已有实体行时一律不补——那说明
        抽取已跑过,无实体行只代表「抽过但没抽到」,重排会白费出站,还会让该数据源
        的图路径在排队期间停用(部分索引的存量文档走回填脚本)。调用方负责 commit。"""
        async with self._s.begin_nested():
            await self._s.execute(
                text(
                    # 参数同时出现在 SELECT 列表与子查询 WHERE 里,不加显式转换
                    # PostgreSQL 会推断出不一致类型(inconsistent types deduced)
                    "INSERT INTO rag.document_entity_jobs"
                    " (document_id, tenant_id, datasource_key)"
                    " SELECT CAST(:d AS uuid), CAST(:t AS uuid), CAST(:k AS varchar)"
                    " WHERE NOT EXISTS ("
                    "  SELECT 1 FROM rag.document_chunk_entities"
                    "  WHERE tenant_id = CAST(:t AS uuid)"
                    "    AND datasource_key = CAST(:k AS varchar)"
                    " )"
                    " ON CONFLICT (document_id) DO NOTHING"
                ),
                {"d": document_id, "t": tenant_id, "k": datasource_key},
            )

    async def clear_entity_job(self, *, document_id: str) -> None:
        """删除未在执行的抽取作业(手动补抽后避免 worker 重复出站)。"""
        await self._s.execute(
            text(
                "DELETE FROM rag.document_entity_jobs WHERE document_id=:d AND status <> 'RUNNING'"
            ),
            {"d": document_id},
        )

    async def claim_entity_job(self) -> dict[str, Any] | None:
        """领取最早 QUEUED 作业并置 RUNNING(SKIP LOCKED 支持多 worker)。"""
        row = (
            (
                await self._s.execute(
                    text(
                        "WITH next AS ("
                        " SELECT document_id FROM rag.document_entity_jobs"
                        " WHERE status='QUEUED'"
                        "   AND (attempts = 0 OR updated_at <="
                        "        now() - (attempts * :backoff) * interval '1 second')"
                        " ORDER BY created_at"
                        " FOR UPDATE SKIP LOCKED LIMIT 1"
                        ")"
                        " UPDATE rag.document_entity_jobs j"
                        " SET status='RUNNING', attempts=j.attempts+1, updated_at=now()"
                        " FROM next WHERE j.document_id=next.document_id"
                        " RETURNING j.document_id, j.tenant_id, j.datasource_key, j.attempts"
                    ),
                    {"backoff": _ENTITY_RETRY_BACKOFF_SECONDS},
                )
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row is not None else None

    async def mark_entity_job_done(self, *, document_id: str, entities: int) -> None:
        """作业成功终态(实体行数入账;调用方负责 commit)。

        只改 RUNNING:作业被陈旧回收并被他人重领后,原 worker 的终态不得覆盖
        新一轮执行(否则 RUNNING 被写成 DONE/QUEUED,重试上限与状态机都被绕过)。"""
        await self._s.execute(
            text(
                "UPDATE rag.document_entity_jobs"
                " SET status='DONE', entities=:n, error=NULL,"
                "     updated_at=now(), finished_at=now()"
                " WHERE document_id=:d AND status='RUNNING'"
            ),
            {"d": document_id, "n": entities},
        )

    async def mark_entity_job_retry(self, *, document_id: str, error: str) -> None:
        """可重试失败回 QUEUED;重试上限由调用方按 attempts 判定(仅改 RUNNING)。"""
        await self._s.execute(
            text(
                "UPDATE rag.document_entity_jobs"
                " SET status='QUEUED', error=:e, updated_at=now()"
                " WHERE document_id=:d AND status='RUNNING'"
            ),
            {"d": document_id, "e": error[:200]},
        )

    async def mark_entity_job_failed(self, *, document_id: str, error: str) -> None:
        """不可重试或超过重试上限的失败终态(仅改 RUNNING)。"""
        await self._s.execute(
            text(
                "UPDATE rag.document_entity_jobs"
                " SET status='FAILED', error=:e,"
                "     updated_at=now(), finished_at=now()"
                " WHERE document_id=:d AND status='RUNNING'"
            ),
            {"d": document_id, "e": error[:200]},
        )

    async def recover_running_entity_jobs(self) -> int:
        """启动扫描:上个进程中断的 RUNNING 作业回到 QUEUED(调用方 commit)。"""
        result = await self._s.execute(
            text(
                "UPDATE rag.document_entity_jobs"
                " SET status='QUEUED', attempts=greatest(attempts - 1, 0), updated_at=now()"
                " WHERE status='RUNNING'"
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def reclaim_stale_entity_jobs(
        self, *, stale_minutes: int, live_ids: Collection[str] = ()
    ) -> int:
        """回收长时间停在 RUNNING 的作业(进程内任务被取消/连接失效等)。

        作业不心跳,故阈值取保守值:正常抽取远小于此,超过即可判定为无人认领。
        live_ids 是本进程正在抽取的作业:长抽取可能超过阈值,把它们排除在外,
        否则同一文档会被重领并发出第二次抽取(重复计费 + 覆盖式写并发)。
        回收时回退一次 attempts(领取已 +1 但并未真正失败)。"""
        result = await self._s.execute(
            text(
                "UPDATE rag.document_entity_jobs"
                " SET status='QUEUED', attempts=greatest(attempts - 1, 0),"
                "     updated_at=now(), error='stale_running_reclaimed'"
                " WHERE status='RUNNING'"
                "   AND updated_at < now() - (:m * interval '1 minute')"
                "   AND NOT (document_id = ANY(:live))"
            ),
            {"m": stale_minutes, "live": list(live_ids)},
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def _fetch_seed_entities(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        chunk_ids: list[str],
        limit: int,
        anchor_roles: tuple[str, ...] = ANCHOR_ROLES,
        question_norm: str = "",
    ) -> list[str]:
        """种子锚点实体名(来源优先级 + 角色/稀有度排序,确定性 tiebreak)。

        先由种子子块定位文档;锚点优先取「种子命中子块自身」出现的实体,再按
        角色权重、跨文档稀有度与问句重合度排序。这样低频但问句/引文真正需要的
        桥接键不会被整篇文档的高频词挤出;地点/事件/泛词仍不参与桥接。锚点
        出现的文档数超过「已建索引文档数」25% 时剔除(分母只算有锚点实体的
        文档,部分索引下不会被未抽取文档虚增),阈值不低于
        _ENTITY_SEED_MIN_DF;角色为空时不启用图路径。具体性约束在 Python 侧
        过滤,故一次取满 _SEED_FETCH_MAX_ROWS 行再筛。
        """
        if not chunk_ids or limit <= 0:
            return []
        rows = (
            (
                await self._s.execute(
                    text(
                        "WITH seed_docs AS ("  # noqa: S608
                        "  SELECT DISTINCT document_id FROM rag.document_chunks"
                        "  WHERE tenant_id=:t AND datasource_key=:d AND id = ANY(:ids)"
                        "), seed_chunks AS ("
                        "  SELECT id FROM rag.document_chunks"
                        "  WHERE tenant_id=:t AND datasource_key=:d AND id = ANY(:ids)"
                        "), seed AS ("
                        "  SELECT e.name_normalized,"
                        "   count(*) AS seed_hits,"
                        "   count(*) FILTER ("
                        "     WHERE e.chunk_id IN (SELECT id FROM seed_chunks)"
                        "   ) AS seed_child_hits,"
                        f"   max({role_weight_case('e.role')}) AS role_weight"
                        "  FROM rag.document_chunk_entities e"
                        "  WHERE e.tenant_id=:t AND e.datasource_key=:d"
                        "    AND e.document_id IN (SELECT document_id FROM seed_docs)"
                        "    AND e.role = ANY(:roles)"
                        "  GROUP BY e.name_normalized"
                        "), stats AS ("
                        "  SELECT name_normalized, count(DISTINCT document_id) AS doc_df"
                        "  FROM rag.document_chunk_entities"
                        "  WHERE tenant_id=:t AND datasource_key=:d"
                        "    AND role = ANY(:roles)"
                        "    AND name_normalized IN (SELECT name_normalized FROM seed)"
                        "  GROUP BY name_normalized"
                        "), total AS ("
                        "  SELECT count(DISTINCT document_id) AS docs"
                        "  FROM rag.document_chunk_entities"
                        "  WHERE tenant_id=:t AND datasource_key=:d AND role = ANY(:roles)"
                        ")"
                        " SELECT s.name_normalized, s.seed_child_hits"
                        " FROM seed s JOIN stats st USING (name_normalized), total"
                        " WHERE st.doc_df <= greatest("
                        "   CAST(:ratio AS double precision) * total.docs, :min_df)"
                        " ORDER BY (position(s.name_normalized in :qn) > 0) DESC,"
                        "   (s.seed_child_hits > 0) DESC, s.role_weight DESC,"
                        "   st.doc_df ASC, s.seed_child_hits DESC, s.seed_hits DESC,"
                        "   s.name_normalized ASC"
                        " LIMIT :limit"
                    ),
                    {
                        "t": tenant_id,
                        "d": datasource_key,
                        "ids": chunk_ids,
                        "limit": _SEED_FETCH_MAX_ROWS,
                        "roles": list(anchor_roles),
                        "ratio": _ENTITY_SEED_MAX_DF_RATIO,
                        "min_df": _ENTITY_SEED_MIN_DF,
                        "qn": question_norm,
                    },
                )
            )
            .mappings()
            .all()
        )
        child_names = [
            str(row["name_normalized"])
            for row in rows
            if int(row["seed_child_hits"] or 0) > 0
            and is_bridgeable_anchor(str(row["name_normalized"]))
        ]
        doc_names = [
            str(row["name_normalized"])
            for row in rows
            if int(row["seed_child_hits"] or 0) == 0
            and is_bridgeable_anchor(str(row["name_normalized"]))
        ]
        # 种子命中块里的实体是问句直接触达的桥接键,优先且不必再被整篇文档的
        # 高频词/计划名稀释;命中块没有具体锚点时才回落到文档级锚点。文档级
        # 中命中块锚点的短词头变体一并保留(如 …Center / …),供标题主体变体桥接。
        prefixes = [
            name for name in doc_names if any(child.startswith(name + " ") for child in child_names)
        ]
        names = list(dict.fromkeys([*child_names, *prefixes])) if child_names else doc_names
        return names[:limit]

    async def _recall_neighbor_children(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        seed_ids: list[str],
        names: list[str],
        limit: int,
        min_shared: int = 2,
    ) -> list[dict[str, Any]]:
        """实体图一跳邻居:与种子共享 ≥min_shared 个实体、且不在种子集合的父块。

        match_count=共享实体数；role_score 按实体角色加权(运营商/注册号优先,
        型号/产品次之);先按父块聚合(同一父块的多个子块不重复占名额),再按
        文档去重(每文档最多 2 个父块),避免高频文档挤掉其他桥接文档。
        租户+数据源在实体表与块表两端同时过滤，越界候选不进入候选池。
        """
        if not seed_ids or not names or limit <= 0:
            return []
        rows = (
            (
                await self._s.execute(
                    text(
                        # S608 豁免:role_weight_case 由白名单常量生成,不含用户输入
                        "WITH hits AS ("  # noqa: S608
                        " SELECT c.id, c.parent_id, c.document_id, c.source_ref,"
                        "  count(*) AS match_count,"
                        f"  sum({role_weight_case()}) AS role_score"
                        " FROM rag.document_chunk_entities e"
                        " JOIN rag.document_chunks c ON c.id = e.chunk_id"
                        " WHERE e.tenant_id=:t AND e.datasource_key=:d"
                        "   AND e.name_normalized = ANY(:names)"
                        "   AND e.role = ANY(:roles)"
                        "   AND c.tenant_id=:t AND c.datasource_key=:d"
                        "   AND c.chunk_level='CHILD'"
                        "   AND NOT (c.id = ANY(:seed_ids))"
                        "   AND c.document_id NOT IN"
                        "   (SELECT document_id FROM rag.document_chunks WHERE id = ANY(:seed_ids))"
                        " GROUP BY c.id, c.parent_id, c.document_id, c.source_ref"
                        " HAVING count(*) >= :min_shared"
                        "), parent_hits AS ("
                        " SELECT DISTINCT ON (parent_id)"
                        "  id, parent_id, document_id, source_ref, role_score, match_count"
                        " FROM hits"
                        " ORDER BY parent_id, role_score DESC, match_count DESC, id ASC"
                        "), ranked AS ("
                        " SELECT *, row_number() OVER ("
                        "   PARTITION BY document_id"
                        "   ORDER BY role_score DESC, match_count DESC, id ASC"
                        " ) AS doc_rank"
                        " FROM parent_hits"
                        ")"
                        " SELECT id, parent_id, source_ref, match_count"
                        " FROM ranked WHERE doc_rank <= 2"
                        " ORDER BY role_score DESC, match_count DESC, id ASC"
                        " LIMIT :limit"
                    ),
                    {
                        "t": tenant_id,
                        "d": datasource_key,
                        "names": names,
                        "roles": list(ANCHOR_ROLES),
                        "seed_ids": seed_ids,
                        "limit": limit,
                        "min_shared": min_shared,
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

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
        """实体图邻居窄端口:种子实体集 + 一跳邻居候选(不递归)。

        返回 (种子实体规范化名, 邻居子块行);共享数不足门槛时邻居为空。
        extra_names=标题主体等外部种子,与实体表种子按序去重合并;
        question_norm 用于把问句实际提到的锚点排在泛锚点之前。
        租户+数据源双过滤全部在本实现内,调用方不接触 SQL/图库类型。
        """
        names = await self._fetch_seed_entities(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            chunk_ids=seed_ids,
            limit=entity_seed_max,
            question_norm=question_norm,
        )
        if extra_names:
            # 外部种子(标题主体等)同样受具体性约束;合并后仍受 entity_seed_max 上限
            extra = [name for name in extra_names if is_bridgeable_anchor(name)]
            names = list(dict.fromkeys([*extra, *names]))[:entity_seed_max]
        if len(names) < min_shared:
            return names, []
        rows = await self._recall_neighbor_children(
            tenant_id=tenant_id,
            datasource_key=datasource_key,
            seed_ids=seed_ids,
            names=names,
            limit=limit,
            min_shared=min_shared,
        )
        return names, rows

    async def seed_parent_content(
        self, *, tenant_id: str, datasource_key: str, seed_ids: list[str]
    ) -> str | None:
        """种子子块所属文档的标题父块正文(标题主体抽取用;缺失返回 None)。

        取文档首个父块而非种子父块:种子子块可能落在技术页父块,标题页
        才承载「编号 — 运营商/主体」形态。"""
        if not seed_ids:
            return None
        value = (
            await self._s.execute(
                text(
                    "SELECT p.content FROM rag.document_chunks c"
                    " JOIN rag.document_chunks p ON p.document_id = c.document_id"
                    "   AND p.chunk_level='PARENT'"
                    " WHERE c.tenant_id=:t AND c.datasource_key=:d"
                    "   AND c.id = ANY(:ids)"
                    " ORDER BY p.seq, c.seq LIMIT 1"
                ),
                {"t": tenant_id, "d": datasource_key, "ids": seed_ids},
            )
        ).scalar_one_or_none()
        return None if value is None else str(value)

    async def title_bridge_children(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        seed_ids: list[str],
        name: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        """标题主体精确桥:其他文档每文档取标题父块(高置信前缀)。

        name=标题行「—」后的主体(已规范化);只取该实体出现的文档,
        每文档取最早父块(标题页含运营商/主体),让答案能直接枚举与引用。
        df 判定与种子路同口径(超「已建索引文档数」25% 的泛主体不桥接,阈值
        不低于 _ENTITY_SEED_MIN_DF),否则全语料共有的主体会把所有文档的标题
        父块都桥进来。"""
        if not seed_ids or not name or limit <= 0:
            return []
        rows = (
            (
                await self._s.execute(
                    text(
                        # S608 豁免:role_weight_case 由白名单常量生成,不含用户输入
                        "WITH seed_docs AS ("  # noqa: S608
                        "  SELECT DISTINCT document_id FROM rag.document_chunks"
                        "  WHERE tenant_id=:t AND datasource_key=:d AND id = ANY(:ids)"
                        "), anchor_df AS ("
                        "  SELECT count(DISTINCT document_id) AS doc_df"
                        "  FROM rag.document_chunk_entities"
                        "  WHERE tenant_id=:t AND datasource_key=:d"
                        "    AND name_normalized=:name AND role = ANY(:roles)"
                        "), total AS ("
                        "  SELECT count(DISTINCT document_id) AS docs"
                        "  FROM rag.document_chunk_entities"
                        "  WHERE tenant_id=:t AND datasource_key=:d AND role = ANY(:roles)"
                        "), picked AS ("
                        "  SELECT DISTINCT ON (ch.document_id)"
                        "   ch.id, ch.parent_id, ch.source_ref,"
                        "   count(*) OVER (PARTITION BY ch.document_id) AS match_count,"
                        f"   max({role_weight_case(default=0)})"
                        "     OVER (PARTITION BY ch.document_id) AS role_score"
                        "  FROM rag.document_chunk_entities e"
                        "  JOIN rag.document_chunks ch ON ch.id = e.chunk_id"
                        "  JOIN rag.document_chunks p ON p.id = ch.parent_id"
                        "  WHERE e.tenant_id=:t AND e.datasource_key=:d"
                        "    AND e.name_normalized=:name"
                        "    AND e.role = ANY(:roles)"
                        "    AND ch.tenant_id=:t AND ch.datasource_key=:d"
                        "    AND ch.chunk_level='CHILD'"
                        "    AND ch.document_id NOT IN (SELECT document_id FROM seed_docs)"
                        "    AND (SELECT doc_df FROM anchor_df) <= greatest("
                        "      CAST(:ratio AS double precision) * (SELECT docs FROM total),"
                        "      :min_df)"
                        "  ORDER BY ch.document_id, p.seq, ch.id"
                        ")"
                        " SELECT id, parent_id, source_ref, match_count"
                        " FROM picked"
                        " ORDER BY role_score DESC, match_count DESC, source_ref ASC"
                        " LIMIT :limit"
                    ),
                    {
                        "t": tenant_id,
                        "d": datasource_key,
                        "ids": seed_ids,
                        "name": name,
                        "roles": list(ANCHOR_ROLES),
                        "limit": limit,
                        "ratio": _ENTITY_SEED_MAX_DF_RATIO,
                        "min_df": _ENTITY_SEED_MIN_DF,
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def anchor_evidence_children(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        seed_ids: list[str],
        name: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        """桥接锚点的正文证据父块:其他文档每文档至多两条(排除首父块/标题页)。

        标题父块负责枚举与引用,本查询补同一主体的正文证据父块(如
        Owner/Operator 行);只取该实体出现的文档,每文档取前两个非首父块,
        df 判定与标题桥同口径。没有正文证据的文档不返回。
        """
        if not seed_ids or not name or limit <= 0:
            return []
        rows = (
            (
                await self._s.execute(
                    text(
                        # S608 豁免:role_weight_case 由白名单常量生成,不含用户输入
                        "WITH seed_docs AS ("  # noqa: S608
                        "  SELECT DISTINCT document_id FROM rag.document_chunks"
                        "  WHERE tenant_id=:t AND datasource_key=:d AND id = ANY(:ids)"
                        "), doc_first AS ("
                        "  SELECT document_id, min(seq) AS first_seq"
                        "  FROM rag.document_chunks"
                        "  WHERE tenant_id=:t AND datasource_key=:d AND chunk_level='PARENT'"
                        "  GROUP BY document_id"
                        "), anchor_df AS ("
                        "  SELECT count(DISTINCT document_id) AS doc_df"
                        "  FROM rag.document_chunk_entities"
                        "  WHERE tenant_id=:t AND datasource_key=:d"
                        "    AND name_normalized=:name AND role = ANY(:roles)"
                        "), total AS ("
                        "  SELECT count(DISTINCT document_id) AS docs"
                        "  FROM rag.document_chunk_entities"
                        "  WHERE tenant_id=:t AND datasource_key=:d AND role = ANY(:roles)"
                        "), parent_hits AS ("
                        "  SELECT DISTINCT ON (ch.document_id, ch.parent_id)"
                        "   ch.id, ch.parent_id, ch.document_id, ch.source_ref,"
                        "   p.seq AS parent_seq,"
                        "   count(*) OVER (PARTITION BY ch.document_id) AS match_count,"
                        f"   max({role_weight_case(default=0)})"
                        "     OVER (PARTITION BY ch.document_id) AS role_score"
                        "  FROM rag.document_chunk_entities e"
                        "  JOIN rag.document_chunks ch ON ch.id = e.chunk_id"
                        "  JOIN rag.document_chunks p ON p.id = ch.parent_id"
                        "  JOIN doc_first df ON df.document_id = ch.document_id"
                        "  WHERE e.tenant_id=:t AND e.datasource_key=:d"
                        "    AND e.name_normalized=:name"
                        "    AND e.role = ANY(:roles)"
                        "    AND ch.tenant_id=:t AND ch.datasource_key=:d"
                        "    AND ch.chunk_level='CHILD'"
                        "    AND ch.document_id NOT IN (SELECT document_id FROM seed_docs)"
                        "    AND p.seq > df.first_seq"
                        "    AND (SELECT doc_df FROM anchor_df) <= greatest("
                        "      CAST(:ratio AS double precision) * (SELECT docs FROM total),"
                        "      :min_df)"
                        "  ORDER BY ch.document_id, ch.parent_id, p.seq, ch.id"
                        "), ranked AS ("
                        "  SELECT *, row_number() OVER ("
                        "    PARTITION BY document_id"
                        "    ORDER BY parent_seq ASC, id ASC"
                        "  ) AS doc_rank"
                        "  FROM parent_hits"
                        ")"
                        " SELECT id, parent_id, source_ref, match_count, parent_seq"
                        " FROM ranked WHERE doc_rank <= 2"
                        " ORDER BY role_score DESC, match_count DESC, source_ref ASC"
                        " LIMIT :limit"
                    ),
                    {
                        "t": tenant_id,
                        "d": datasource_key,
                        "ids": seed_ids,
                        "name": name,
                        "roles": list(ANCHOR_ROLES),
                        "limit": limit,
                        "ratio": _ENTITY_SEED_MAX_DF_RATIO,
                        "min_df": _ENTITY_SEED_MIN_DF,
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def entity_coverage(self, *, tenant_id: str, datasource_key: str) -> dict[str, int]:
        """实体索引覆盖计数:文档/父块/子块三层有实体数 + 实体行数。

        覆盖门槛按子块口径判定(最细粒度)；文档与父块计数用于观测归因。
        租户+数据源双过滤，空库返回 0 而不是 NULL。
        """
        row = (
            (
                await self._s.execute(
                    text(
                        "SELECT"
                        " (SELECT count(*) FROM rag.documents d"
                        "   WHERE d.tenant_id=:t AND d.datasource_key=:d) AS documents_total,"
                        " (SELECT count(DISTINCT e.document_id)"
                        "   FROM rag.document_chunk_entities e"
                        "   WHERE e.tenant_id=:t AND e.datasource_key=:d)"
                        "   AS documents_with_entities,"
                        " (SELECT count(*) FROM rag.document_chunks c"
                        "   WHERE c.tenant_id=:t AND c.datasource_key=:d"
                        "     AND c.chunk_level='PARENT') AS parents_total,"
                        " (SELECT count(DISTINCT c.parent_id)"
                        "   FROM rag.document_chunk_entities e"
                        "   JOIN rag.document_chunks c ON c.id=e.chunk_id"
                        "   WHERE e.tenant_id=:t AND e.datasource_key=:d"
                        "     AND c.chunk_level='CHILD') AS parents_with_entities,"
                        " (SELECT count(*) FROM rag.document_chunks c"
                        "   WHERE c.tenant_id=:t AND c.datasource_key=:d"
                        "     AND c.chunk_level='CHILD') AS children_total,"
                        " (SELECT count(DISTINCT e.chunk_id)"
                        "   FROM rag.document_chunk_entities e"
                        "   WHERE e.tenant_id=:t AND e.datasource_key=:d)"
                        "   AS children_with_entities,"
                        " (SELECT count(*) FROM rag.document_chunk_entities e"
                        "   WHERE e.tenant_id=:t AND e.datasource_key=:d) AS entity_rows,"
                        " (SELECT count(DISTINCT e.name_normalized)"
                        "   FROM rag.document_chunk_entities e"
                        "   WHERE e.tenant_id=:t AND e.datasource_key=:d) AS distinct_names"
                    ),
                    {"t": tenant_id, "d": datasource_key},
                )
            )
            .mappings()
            .one()
        )
        return {key: int(value or 0) for key, value in row.items()}

    async def count_entities(self, *, document_id: str) -> int:
        """文档实体行数(enrich 响应面)。"""
        return int(
            (
                await self._s.execute(
                    text("SELECT count(*) FROM rag.document_chunk_entities WHERE document_id=:d"),
                    {"d": document_id},
                )
            ).scalar_one()
        )

    async def fetch_contents_by_refs(self, *, tenant_id: str, refs: list[str]) -> dict[str, str]:
        """按 source_ref 取父块正文(评分证据装配;tenant 收敛,缺 ref 跳过)。"""
        if not refs:
            return {}
        rows = (
            await self._s.execute(
                text(
                    "SELECT source_ref, content FROM rag.document_chunks"
                    " WHERE source_ref = ANY(:refs) AND tenant_id=:t"
                    " AND chunk_level='PARENT'"
                ),
                {"refs": refs, "t": tenant_id},
            )
        ).all()
        return {str(r[0]): str(r[1] or "") for r in rows if r[0] is not None}

    async def fetch_child_texts(
        self, *, tenant_id: str, datasource_key: str, child_ids: list[str]
    ) -> dict[str, str]:
        """精排候选池子块正文批量取回(启用精排时才调用,
        未启用路径零成本)。返回 {child_id: content};已删块自然缺席。"""
        if not child_ids:
            return {}
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, content FROM rag.document_chunks"
                        " WHERE id = ANY(:ids) AND tenant_id=:t AND datasource_key=:d"
                        "   AND chunk_level='CHILD'"
                    ),
                    {"ids": child_ids, "t": tenant_id, "d": datasource_key},
                )
            )
            .mappings()
            .all()
        )
        return {str(r["id"]): str(r["content"]) for r in rows}

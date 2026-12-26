"""document-rag 仓储·读与检索路径:列表、向量/全文召回、父子块查询。"""

import logging
from typing import Any

from sqlalchemy import text

from kongming.rag.catalog import vec_literal
from kongming.rag.documents_repo_common import DocumentRepoBase
from kongming.rag.documents_repo_constants import FALLBACK_MIN_SCORE, PROFILE_ALIAS_LIMIT
from kongming.rag.fulltext_predicates import and_predicate, or_predicate

_log = logging.getLogger(__name__)


class DocumentQueryRepo(DocumentRepoBase):  # pylint: disable=too-many-public-methods  # 文档读/检索仓储
    async def links_for_documents(
        self, *, tenant_id: str, datasource_key: str, document_ids: list[str]
    ) -> list[dict[str, Any]]:
        """源文档的链接行(查询期按 target_key 解析目标文档)。"""
        if not document_ids:
            return []
        rows = (
            (
                await self._read(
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

    async def profile_aliases(self, *, tenant_id: str, datasource_key: str) -> list[dict[str, Any]]:
        """当前租户/数据源的画像别名集(实体链接精确匹配输入)。

        整表读有上限(检索热路径每查询都读);按 document_id 倒序取最新的
        PROFILE_ALIAS_LIMIT 行,超限截断并告警——升序会让新增文档的别名被静默丢弃。"""
        rows = (
            (
                await self._read(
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
                        "limit": PROFILE_ALIAS_LIMIT + 1,
                    },
                )
            )
            .mappings()
            .all()
        )
        if len(rows) > PROFILE_ALIAS_LIMIT:
            _log.warning(
                "画像别名超出整表读上限(limit=%d),仅保留最新文档的别名", PROFILE_ALIAS_LIMIT
            )
            rows = rows[:PROFILE_ALIAS_LIMIT]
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
                await self._read(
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
                await self._read(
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
        rows = (await self._read(text(sql), params)).mappings().all()
        return [dict(r) for r in rows]

    async def list_document_names(
        self, *, tenant_id: str, datasource_key: str
    ) -> list[dict[str, Any]]:
        """租户+数据源下的文档 id/名称(提及桥接与链接桥接的轻量读取)。

        只取两列,避免检索热路径为了标题匹配回传整行元数据;语义与
        list_documents 的未分页形态一致,按更新时间倒序。"""
        rows = (
            (
                await self._read(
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
        rows = (await self._read(text(sql), params)).mappings().all()
        return [dict(r) for r in rows]

    async def recall_children_vector(
        self, *, tenant_id: str, datasource_key: str, vector: list[float], top_k: int
    ) -> list[dict[str, Any]]:
        rows = (
            (
                await self._read(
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
        """AND 轮谓词:全词条匹配(单源见 fulltext_predicates)。"""
        return "   " + and_predicate(self._ts)

    @property
    def _ft_or_pred(self) -> str:
        """内容词兜底轮谓词:任一词条命中(词条限 length >= 2,
        滤掉单字虚词);外部文本不进 to_tsquery 语法位。"""
        return "   " + or_predicate(self._ts)  # {ts} 白名单校验配置名(标识符无法绑定参数,豁免内插)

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
                await self._read(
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
        名次无意义,低于 FALLBACK_MIN_SCORE 的兜底命中不进入融合。"""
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
        return [row for row in or_rows if float(row.get("score") or 0.0) >= FALLBACK_MIN_SCORE]

    async def parents_for_documents(
        self, *, tenant_id: str, document_ids: list[str]
    ) -> list[dict[str, Any]]:
        """目标文档的全部父块(id/seq/正文),供链接目标内候选打分。"""
        if not document_ids:
            return []
        rows = (
            (
                await self._read(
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
                await self._read(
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
                await self._read(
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
                await self._read(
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

    async def fetch_contents_by_refs(self, *, tenant_id: str, refs: list[str]) -> dict[str, str]:
        """按 source_ref 取父块正文(评分证据装配;tenant 收敛,缺 ref 跳过)。"""
        if not refs:
            return {}
        rows = (
            await self._read(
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
                await self._read(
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

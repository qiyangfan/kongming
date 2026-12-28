"""document-rag 仓储·实体伴表:实体写入、召回查询与覆盖统计。"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import text

from kongming.db import uuid7
from kongming.rag.documents_repo_common import DocumentRepoBase
from kongming.rag.documents_repo_constants import (
    ENTITY_SEED_MAX_DF_RATIO,
    ENTITY_SEED_MIN_DF,
    JOB_QUEUED,
    JOB_RUNNING,
    SEED_FETCH_MAX_ROWS,
)
from kongming.rag.entity_roles import ANCHOR_ROLES, is_bridgeable_anchor, role_weight_case


class DocumentEntityRepo(DocumentRepoBase):  # pylint: disable=too-many-public-methods  # 实体伴表仓储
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

    async def fetch_doc_for_enrich(
        self, *, tenant_id: str, doc_id: str, datasource_key: str | None = None
    ) -> dict[str, Any] | None:
        """文档行 + 全部块(enrich 抽取输入;块按 seq 序)。租户(可选数据源)收敛,范围外 404 同形。"""
        sql = "SELECT id, doc_name, datasource_key FROM rag.documents WHERE id=:i AND tenant_id=:t"
        params: dict[str, object] = {"i": doc_id, "t": tenant_id}
        if datasource_key is not None:
            sql += " AND datasource_key=:d"
            params["d"] = datasource_key
        doc = (
            (
                await self._read(
                    text(sql),
                    params,
                )
            )
            .mappings()
            .one_or_none()
        )
        if doc is None:
            return None
        chunks = (
            (
                await self._read(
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
                await self._read(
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
            await self._read(
                text(
                    f"SELECT EXISTS ("  # noqa: S608  # {JOB_*} 为模块级状态常量
                    " SELECT 1 FROM rag.document_chunk_entities"
                    " WHERE tenant_id=:t AND datasource_key=:d AND role = ANY(:roles)"
                    ") AND NOT EXISTS ("
                    " SELECT 1 FROM rag.document_entity_jobs"
                    " WHERE tenant_id=:t AND datasource_key=:d"
                    f"   AND status IN ('{JOB_QUEUED}','{JOB_RUNNING}')"
                    ")"
                ),
                {"t": tenant_id, "d": datasource_key, "roles": list(ANCHOR_ROLES)},
            )
        ).scalar_one()
        return bool(value)

    # ── 文档实体抽取作业(上传/导入登记,后台 worker 领取) ──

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
        ENTITY_SEED_MIN_DF;角色为空时不启用图路径。具体性约束在 Python 侧
        过滤,故一次取满 SEED_FETCH_MAX_ROWS 行再筛。
        """
        if not chunk_ids or limit <= 0:
            return []
        rows = (
            (
                await self._read(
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
                        "limit": SEED_FETCH_MAX_ROWS,
                        "roles": list(anchor_roles),
                        "ratio": ENTITY_SEED_MAX_DF_RATIO,
                        "min_df": ENTITY_SEED_MIN_DF,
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
                await self._read(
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
            await self._read(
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
        不低于 ENTITY_SEED_MIN_DF),否则全语料共有的主体会把所有文档的标题
        父块都桥进来。"""
        if not seed_ids or not name or limit <= 0:
            return []
        rows = (
            (
                await self._read(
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
                        "ratio": ENTITY_SEED_MAX_DF_RATIO,
                        "min_df": ENTITY_SEED_MIN_DF,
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
                await self._read(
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
                        "ratio": ENTITY_SEED_MAX_DF_RATIO,
                        "min_df": ENTITY_SEED_MIN_DF,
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
                await self._read(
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
                await self._read(
                    text("SELECT count(*) FROM rag.document_chunk_entities WHERE document_id=:d"),
                    {"d": document_id},
                )
            ).scalar_one()
        )

"""document-rag 仓储共享常量、SQL 模板与写路径公共 helpers。"""

from dataclasses import dataclass

from sqlalchemy import text as text

from kongming.db import uuid7 as uuid7
from kongming.rag.catalog import vec_literal
from kongming.rag.chunker import index_text

# 实体作业状态机(QUEUED→RUNNING→DONE/FAILED,失败回 QUEUED 重试 ≤3 次);
# 与导入作业(document_imports.QUEUED 等五态)是不同状态机,各自单源
JOB_QUEUED = "QUEUED"
JOB_RUNNING = "RUNNING"
JOB_DONE = "DONE"
JOB_FAILED = "FAILED"
ENTITY_SEED_MAX_DF_RATIO = 0.25  # 锚点角色实体跨文档 df 上限(泛化实体不桥接)
# df 阈值下限:跨文档桥接的最小形态是 df=2,语料不足 8 份时比例阈值会低于 2,
# 锚点全被剔除、图路径恒空却仍报「已启用」;下限保证小语料也按最小形态放行
ENTITY_SEED_MIN_DF = 2
# 画像别名整表读的上限(检索热路径每查询都读;超限只影响精确别名链接的覆盖)
PROFILE_ALIAS_LIMIT = 5000
# 种子分页取数的行数上限(防极端语料把查询拖长)
SEED_FETCH_MAX_ROWS = 2000
# 抽取失败重试的退避基数(秒):第 n 次重试前需等待 n×基数,避免限流时连打
ENTITY_RETRY_BACKOFF_SECONDS = 30

INSERT_DOCUMENT_SQL = (
    "INSERT INTO rag.documents"
    " (id, tenant_id, datasource_key, doc_name, content_hash, block_count,"
    "  page_count, parse_profile, parser_version)"
    " VALUES (:i, :t, :d, :n, :h, :bc, :pc, :pp, :pv)"
)

# 兜底轮得分下限:部分命中实测 ≈1e-20,全词命中 ≈0.1,阈值取两者之间数量级
FALLBACK_MIN_SCORE = 1e-9


def chunk_insert_sql(ts_config: str) -> str:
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
class DocWrite:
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
class ChunkWrite:
    """一次文档写入的块级公共上下文(插入参数与块 id 映射共用)。"""

    doc: dict[str, object]
    seq_to_id: dict[int, str]


def chunk_params(
    chunk: dict[str, object], ctx: ChunkWrite, vec: list[float] | None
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

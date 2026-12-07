"""退役文档实体伴表:实体抽取与实体图召回已删除,伴表不再有读写方。

表内数据是抽取实验的派生索引,不属于业务事实;删除后由 0063 迁移的历史
保留可追溯。降级重建空表结构(不恢复数据)。
"""

from alembic import op

revision = "0084"
down_revision = "0083"
branch_labels = None
depends_on = None

RECREATE = """
CREATE TABLE rag.document_chunk_entities (
    id              UUID PRIMARY KEY,
    document_id     UUID NOT NULL REFERENCES rag.documents(id) ON DELETE CASCADE,
    chunk_id        UUID NOT NULL REFERENCES rag.document_chunks(id) ON DELETE CASCADE,
    tenant_id       UUID NOT NULL,
    datasource_key  VARCHAR(64) NOT NULL,
    name            VARCHAR(200) NOT NULL,
    name_normalized VARCHAR(200) NOT NULL,
    name_tsv        tsvector NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_doc_entities_chunk_name UNIQUE (chunk_id, name_normalized)
);
CREATE INDEX idx_doc_entities_join ON rag.document_chunk_entities
    (tenant_id, datasource_key, name_normalized);
CREATE INDEX idx_doc_entities_name_tsv ON rag.document_chunk_entities USING gin (name_tsv);
"""


def _statements(ddl: str) -> list[str]:
    no_comments = "\n".join(line.split("--", 1)[0] for line in ddl.splitlines())
    return [s.strip() for s in no_comments.split(";") if s.strip()]


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS rag.document_chunk_entities")


def downgrade() -> None:
    for stmt in _statements(RECREATE):
        op.execute(stmt)

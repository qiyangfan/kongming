"""重建文档实体伴表(角色化)并新增后台抽取作业表。

0084 已按退役 drop 伴表且不回改(ADR-004);本迁移按角色化实体图重建成表:
实体带角色(只有锚点角色参与跨文档桥接),并新增抽取作业表——上传/导入只
登记作业,后台 worker 领取抽取,排队或执行中的作业未清空时图路径停用。

Revision ID: 0085
Revises: 0084
Create Date: 2026-12-04

降级语义:downgrade 会 DROP 两张表,实体行与作业状态不保留;恢复需重跑
scripts/enqueue_entity_jobs.py 由 worker 全量重抽(与 0084 同口径)。
"""

from alembic import op

revision = "0085"
down_revision = "0084"
branch_labels = None
depends_on = None

DDL = """
CREATE TABLE rag.document_chunk_entities (
    id              UUID PRIMARY KEY,
    document_id     UUID NOT NULL REFERENCES rag.documents(id) ON DELETE CASCADE,
    chunk_id        UUID NOT NULL REFERENCES rag.document_chunks(id) ON DELETE CASCADE,
    tenant_id       UUID NOT NULL,
    datasource_key  VARCHAR(64) NOT NULL,
    name            VARCHAR(200) NOT NULL,
    name_normalized VARCHAR(200) NOT NULL,
    role            VARCHAR(32) NOT NULL DEFAULT 'OTHER',
    name_tsv        tsvector NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_doc_entities_chunk_name UNIQUE (chunk_id, name_normalized),
    CONSTRAINT ck_doc_entities_role CHECK (role IN ('OPERATOR','REGISTRATION','MODEL',
        'PRODUCT','CONTRACT_ID','LOCATION','PERSON','ORG','EVENT','OTHER'))
);
CREATE INDEX idx_doc_entities_join ON rag.document_chunk_entities
    (tenant_id, datasource_key, name_normalized);
CREATE INDEX idx_doc_entities_name_tsv ON rag.document_chunk_entities USING gin (name_tsv);
CREATE INDEX idx_doc_entities_role ON rag.document_chunk_entities
    (tenant_id, datasource_key, role, name_normalized);
CREATE TABLE rag.document_entity_jobs (
    document_id    UUID PRIMARY KEY REFERENCES rag.documents(id) ON DELETE CASCADE,
    tenant_id      UUID NOT NULL,
    datasource_key VARCHAR(64) NOT NULL,
    status         VARCHAR(16) NOT NULL DEFAULT 'QUEUED'
        CHECK (status IN ('QUEUED','RUNNING','DONE','FAILED')),
    attempts       INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    entities       INTEGER NOT NULL DEFAULT 0 CHECK (entities >= 0),
    error          VARCHAR(200) NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ NULL
);
CREATE INDEX idx_doc_entity_jobs_claim ON rag.document_entity_jobs (status, created_at);
CREATE INDEX idx_doc_entity_jobs_tenant ON rag.document_entity_jobs
    (tenant_id, datasource_key, status);
"""


def _statements(ddl: str) -> list[str]:
    no_comments = "\n".join(line.split("--", 1)[0] for line in ddl.splitlines())
    return [s.strip() for s in no_comments.split(";") if s.strip()]


def upgrade() -> None:
    for stmt in _statements(DDL):
        op.execute(stmt)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS rag.document_entity_jobs")
    op.execute("DROP TABLE IF EXISTS rag.document_chunk_entities")

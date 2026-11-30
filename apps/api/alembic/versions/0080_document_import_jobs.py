"""文档异步导入作业/页面与页级块字段(add-multimodal-document-ingestion D3/D10)。

作业状态 QUEUED/RUNNING/SUCCEEDED/FAILED/CANCELLED;活动作业按
(tenant, datasource, doc_name) 唯一,防同一文档并发导入。页面行只在整份
文档成功后随文档/块同事务落库;存量文档 page_count=0、页/块字段 NULL,
检索与引用行为不变。

Revision ID: 0080
Revises: 0079
Create Date: 2026-11-30
"""

from sqlalchemy import text

from alembic import op

revision = "0080"
down_revision = "0079"
branch_labels = None
depends_on = None

_UPGRADE = """
CREATE TABLE rag.document_import_jobs (
    id              UUID PRIMARY KEY,
    tenant_id       UUID NOT NULL,
    datasource_key  VARCHAR(64) NOT NULL,
    doc_name        VARCHAR(200) NOT NULL,
    content_hash    VARCHAR(64) NOT NULL,
    mime            VARCHAR(128) NOT NULL,
    size_bytes      BIGINT NOT NULL CHECK (size_bytes >= 0),
    source_path     TEXT NOT NULL,
    status          VARCHAR(16) NOT NULL
                    CHECK (status IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELLED')),
    parser_profile  VARCHAR(16) NOT NULL CHECK (parser_profile IN ('auto','visual')),
    provider        VARCHAR(64) NULL,
    model           VARCHAR(128) NULL,
    pages_total     INTEGER NOT NULL DEFAULT 0 CHECK (pages_total >= 0),
    pages_done      INTEGER NOT NULL DEFAULT 0
                    CHECK (pages_done >= 0 AND pages_done <= pages_total),
    error_code      VARCHAR(64) NULL,
    error_message   TEXT NULL,
    document_id     UUID NULL REFERENCES rag.documents(id) ON DELETE SET NULL,
    created_by      UUID NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ NULL,
    attempt         INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0)
);

CREATE UNIQUE INDEX uq_doc_import_active
    ON rag.document_import_jobs (tenant_id, datasource_key, doc_name)
    WHERE status IN ('QUEUED','RUNNING');

CREATE INDEX idx_doc_import_jobs_worker
    ON rag.document_import_jobs (status, created_at);

CREATE INDEX idx_doc_import_jobs_tenant
    ON rag.document_import_jobs (tenant_id, datasource_key, created_at DESC);

CREATE TABLE rag.document_pages (
    id           UUID PRIMARY KEY,
    document_id  UUID NOT NULL REFERENCES rag.documents(id) ON DELETE CASCADE,
    job_id       UUID NOT NULL REFERENCES rag.document_import_jobs(id) ON DELETE CASCADE,
    page_no      INTEGER NOT NULL CHECK (page_no >= 1),
    parser       VARCHAR(16) NOT NULL CHECK (parser IN ('text','vision')),
    status       VARCHAR(16) NOT NULL CHECK (status IN ('SUCCEEDED','FAILED')),
    layout_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
    confidence   REAL NULL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    source_sha   VARCHAR(64) NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_document_pages_doc_no UNIQUE (document_id, page_no)
);

CREATE INDEX idx_document_pages_job ON rag.document_pages (job_id, page_no);

ALTER TABLE rag.documents
    ADD COLUMN page_count INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN parse_profile VARCHAR(16) NULL,
    ADD COLUMN parser_version VARCHAR(64) NULL;

ALTER TABLE rag.document_chunks
    ADD COLUMN page_start INTEGER NULL,
    ADD COLUMN page_end INTEGER NULL,
    ADD COLUMN block_seq INTEGER NULL;
"""

_DOWNGRADE = """
DROP TABLE IF EXISTS rag.document_pages;
DROP TABLE IF EXISTS rag.document_import_jobs;
ALTER TABLE rag.document_chunks
    DROP COLUMN IF EXISTS block_seq,
    DROP COLUMN IF EXISTS page_end,
    DROP COLUMN IF EXISTS page_start;
ALTER TABLE rag.documents
    DROP COLUMN IF EXISTS parser_version,
    DROP COLUMN IF EXISTS parse_profile,
    DROP COLUMN IF EXISTS page_count;
"""


def _statements(ddl: str) -> list[str]:
    return [s.strip() for s in ddl.split(";") if s.strip()]


def upgrade() -> None:
    for stmt in _statements(_UPGRADE):
        op.get_bind().execute(text(stmt))


def downgrade() -> None:
    for stmt in _statements(_DOWNGRADE):
        op.get_bind().execute(text(stmt))

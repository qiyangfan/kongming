"""文档结构图:跨文档链接伴表(入库建图,查询按链接一跳)。

Revision ID: 0082
Revises: 0081
Create Date: 2026-11-30
"""

from sqlalchemy import text

from alembic import op

revision = "0082"
down_revision = "0081"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        text(
            """
            CREATE TABLE rag.document_links (
                id uuid PRIMARY KEY,
                tenant_id uuid NOT NULL,
                datasource_key varchar(64) NOT NULL,
                source_document_id uuid NOT NULL
                    REFERENCES rag.documents(id) ON DELETE CASCADE,
                source_parent_id uuid NULL
                    REFERENCES rag.document_chunks(id) ON DELETE CASCADE,
                target_title varchar(256) NOT NULL,
                target_url text NOT NULL,
                target_key varchar(512) NOT NULL,
                created_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
    )
    bind.execute(
        text("CREATE INDEX idx_document_links_source ON rag.document_links (source_document_id)")
    )
    bind.execute(
        text(
            "CREATE INDEX idx_document_links_target_key"
            " ON rag.document_links (tenant_id, datasource_key, target_key)"
        )
    )
    bind.execute(
        text(
            "CREATE UNIQUE INDEX uq_document_links_parent_target"
            " ON rag.document_links (source_parent_id, target_key)"
            " WHERE source_parent_id IS NOT NULL"
        )
    )


def downgrade() -> None:
    op.get_bind().execute(text("DROP TABLE IF EXISTS rag.document_links"))

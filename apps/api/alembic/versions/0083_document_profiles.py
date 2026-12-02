"""文档画像:实体链接的租户级语义底座(随文档级联清理)。

Revision ID: 0083
Revises: 0082
Create Date: 2026-12-01
"""

from sqlalchemy import text

from alembic import op

revision = "0083"
down_revision = "0082"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        text(
            """
            CREATE TABLE rag.document_profiles (
                document_id uuid PRIMARY KEY
                    REFERENCES rag.documents(id) ON DELETE CASCADE,
                tenant_id uuid NOT NULL,
                datasource_key varchar(64) NOT NULL,
                title varchar(200) NOT NULL,
                profile_text text NOT NULL,
                alias_keys text[] NOT NULL DEFAULT '{}',
                embedding halfvec(2560),
                updated_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
    )
    bind.execute(
        text(
            "CREATE INDEX idx_document_profiles_ds"
            " ON rag.document_profiles (tenant_id, datasource_key)"
        )
    )
    bind.execute(
        text(
            "CREATE INDEX idx_document_profiles_embedding ON rag.document_profiles"
            " USING hnsw (embedding halfvec_cosine_ops)"
        )
    )


def downgrade() -> None:
    op.get_bind().execute(text("DROP TABLE IF EXISTS rag.document_profiles"))

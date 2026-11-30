"""文档导入作业增 parser_version(视觉/解析版本归因,不改问答图)。

作业创建时 parser_version 未知,由 worker 在开始/成功时写入;存量行 NULL。
Revision ID: 0081
Revises: 0080
Create Date: 2026-11-30
"""

from sqlalchemy import text

from alembic import op

revision = "0081"
down_revision = "0080"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().execute(
        text("ALTER TABLE rag.document_import_jobs ADD COLUMN parser_version VARCHAR(64) NULL")
    )


def downgrade() -> None:
    op.get_bind().execute(
        text("ALTER TABLE rag.document_import_jobs DROP COLUMN IF EXISTS parser_version")
    )

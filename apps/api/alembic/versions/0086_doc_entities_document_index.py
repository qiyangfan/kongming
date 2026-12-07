"""实体伴表补 document_id 索引(按文档覆盖式重抽与文档级联删除的访问路径)。

0085 建表未给 document_id 打头建索引:replace_entities 的按文档 DELETE 与
rag.documents 行删除的 CASCADE 都会退化成全表扫,该表按「子块 × 实体」增长、
量级最大。

Revision ID: 0086
Revises: 0085
Create Date: 2026-12-07

降级语义:只删索引,表与数据不动。
"""

from alembic import op

revision = "0086"
down_revision = "0085"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_doc_entities_document"
        " ON rag.document_chunk_entities (document_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_doc_entities_document")

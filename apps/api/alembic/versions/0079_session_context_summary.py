"""chat_session 会话前情摘要列:摘要正文、水位与版本(add-session-context-summary D1)。

摘要与会话 1:1,随会话行生存;水位=已摘要到的最后一条消息 id(uuid7 单调),
版本用于并发 CAS 收口。三列均可空/有默认,无回填——无摘要会话行为与现状一致。

Revision ID: 0079
Revises: 0078
Create Date: 2026-11-30
"""

from sqlalchemy import text

from alembic import op

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None

_UPGRADE = """
ALTER TABLE public.chat_session
    ADD COLUMN context_summary TEXT NULL,
    ADD COLUMN summary_watermark UUID NULL,
    ADD COLUMN summary_revision INTEGER NOT NULL DEFAULT 0;
"""

_DOWNGRADE = """
ALTER TABLE public.chat_session
    DROP COLUMN IF EXISTS summary_revision,
    DROP COLUMN IF EXISTS summary_watermark,
    DROP COLUMN IF EXISTS context_summary;
"""


def upgrade() -> None:
    op.get_bind().execute(text(_UPGRADE))


def downgrade() -> None:
    op.get_bind().execute(text(_DOWNGRADE))

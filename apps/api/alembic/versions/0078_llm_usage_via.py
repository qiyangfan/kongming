"""直连 LLM 用量出口归因:sys_llm_usage 追加 via(llm-usage-provenance)。

via 只影响控制面非计费事件口径(仅 direct 上报),不参与路由/计费;
旧 agent 与存量行落 unknown,不转发。只增列,不改既有约束。

Revision ID: 0078
Revises: 0077
Create Date: 2026-11-30
"""

from sqlalchemy import text

from alembic import op

revision = "0078"
down_revision = "0077"
branch_labels = None
depends_on = None

_UPGRADE = """
ALTER TABLE public.sys_llm_usage
    ADD COLUMN via VARCHAR(16) NOT NULL DEFAULT 'unknown'
        CHECK (via IN ('muniu', 'direct', 'unknown'));
"""

_DOWNGRADE = """
ALTER TABLE public.sys_llm_usage DROP COLUMN IF EXISTS via;
"""


def _statements(ddl: str) -> list[str]:
    return [s.strip() for s in ddl.split(";") if s.strip()]


def upgrade() -> None:
    for stmt in _statements(_UPGRADE):
        op.get_bind().execute(text(stmt))


def downgrade() -> None:
    for stmt in _statements(_DOWNGRADE):
        op.get_bind().execute(text(stmt))

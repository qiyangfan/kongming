"""聊天轮状态表:进程外轮状态与崩溃收尾依据(add-chat-turn-resume D1)。

流式问答轮在开答前写入 RUNNING,三类收敛点更新终态;api 启动扫描悬空
RUNNING 行并收尾。行量级与消息同阶,本期不设清理任务(登记边界)。
降级仅删表:已收敛的 FAILED 行属如实历史,删表不重建。

Revision ID: 0077
Revises: 0076
Create Date: 2026-11-29
"""

from sqlalchemy import text

from alembic import op

revision = "0077"
down_revision = "0076"
branch_labels = None
depends_on = None

_UPGRADE = """
CREATE TABLE public.chat_turns (
    id                   UUID PRIMARY KEY,
    trace_id             VARCHAR(64) NOT NULL UNIQUE,
    session_id           UUID NOT NULL
                         REFERENCES public.chat_session(id) ON DELETE CASCADE,
    user_id              UUID NOT NULL,
    status               VARCHAR(16) NOT NULL
                         CHECK (status IN ('RUNNING', 'COMPLETED', 'CANCELLED', 'FAILED')),
    assistant_message_id UUID,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_chat_turns_running
    ON public.chat_turns (created_at)
    WHERE status = 'RUNNING';

CREATE INDEX idx_chat_turns_session
    ON public.chat_turns (session_id, created_at DESC);
"""

_DOWNGRADE = """
DROP TABLE IF EXISTS public.chat_turns;
"""


def _statements(ddl: str) -> list[str]:
    return [s.strip() for s in ddl.split(";") if s.strip()]


def upgrade() -> None:
    for stmt in _statements(_UPGRADE):
        op.get_bind().execute(text(stmt))


def downgrade() -> None:
    for stmt in _statements(_DOWNGRADE):
        op.get_bind().execute(text(stmt))

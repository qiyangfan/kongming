"""标记 query_history 样本的可见范围是否经过验证。

旧版本回写没有携带调用者团队，可能把团队样本记录成公共样本。存量行保持
未验证并退出召回，由修复后的回写重新验证后恢复。
"""

from alembic import op

revision = "0092_query_hist_visibility"
down_revision = "0091_tool_exec_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """存量行默认未验证；之后新增行默认视为由当前代码验证。"""
    op.execute(
        "ALTER TABLE rag.query_history"
        " ADD COLUMN visibility_verified BOOLEAN NOT NULL DEFAULT FALSE"
    )
    op.execute("ALTER TABLE rag.query_history ALTER COLUMN visibility_verified SET DEFAULT TRUE")


def downgrade() -> None:
    op.execute("ALTER TABLE rag.query_history DROP COLUMN visibility_verified")

"""确认型工具执行前先持久记录执行状态,避免恢复时重复触发外部操作。"""

from sqlalchemy import text

from alembic import op

revision = "0091_tool_exec_state"
down_revision = "0090_user_prefs_column_types"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """允许审计记录表示已开始但结果尚未确认的写操作。"""
    op.execute(
        text("ALTER TABLE public.sys_tool_audit DROP CONSTRAINT sys_tool_audit_status_check")
    )
    op.execute(
        text(
            "ALTER TABLE public.sys_tool_audit"
            " ADD CONSTRAINT sys_tool_audit_status_check CHECK (status IN ("
            " 'EXECUTED', 'REJECTED', 'ERROR', 'RATE_LIMITED', 'PENDING_CONFIRM',"
            " 'EXECUTING', 'CONFIRM_REJECTED', 'CONFIRM_EXPIRED'))"
        )
    )


def downgrade() -> None:
    """将未确认的执行状态收敛为失败后恢复原状态约束。"""
    op.execute(text("UPDATE public.sys_tool_audit SET status = 'ERROR' WHERE status = 'EXECUTING'"))
    op.execute(
        text("ALTER TABLE public.sys_tool_audit DROP CONSTRAINT sys_tool_audit_status_check")
    )
    op.execute(
        text(
            "ALTER TABLE public.sys_tool_audit"
            " ADD CONSTRAINT sys_tool_audit_status_check CHECK (status IN ("
            " 'EXECUTED', 'REJECTED', 'ERROR', 'RATE_LIMITED', 'PENDING_CONFIRM',"
            " 'CONFIRM_REJECTED', 'CONFIRM_EXPIRED'))"
        )
    )

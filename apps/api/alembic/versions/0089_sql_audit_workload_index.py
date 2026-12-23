"""为审计负载分析建立数据源与时间范围索引。"""

from alembic import op

revision = "0089"
down_revision = "0088"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX idx_sql_audit_workload_source_time "
        "ON public.sys_sql_audit (datasource_key, created_at, id) "
        "INCLUDE (tenant_id, duration_ms) "
        "WHERE verdict='PASS' AND duration_ms IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX public.idx_sql_audit_workload_source_time")

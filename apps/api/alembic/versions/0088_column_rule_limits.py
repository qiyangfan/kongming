"""列级规则增加由连弩执行的 SQL 限额。"""

from alembic import op

revision = "0088"
down_revision = "0087"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE public.sys_datasource_column_rule "
        "ADD COLUMN max_complexity INTEGER CHECK (max_complexity IS NULL OR max_complexity > 0), "
        "ADD COLUMN max_in_values INTEGER CHECK (max_in_values IS NULL OR max_in_values > 0)"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE public.sys_datasource_column_rule "
        "DROP COLUMN max_complexity, DROP COLUMN max_in_values"
    )

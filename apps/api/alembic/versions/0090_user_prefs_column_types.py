"""user_prefs 列类型对齐全仓约定:UUID v7 主键/外键 + JSONB(ADR-004)。

0029 建表时误用 String(36)/JSON;运行期 SQL 已按 jsonb 语义使用(prefs::jsonb
合并),此处把存储类型修正过来,消除查询期反复手转。

Revision ID: 0090_user_prefs_column_types
Revises: 0089_sql_audit_workload_index
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0090_user_prefs_column_types"
down_revision: str | Sequence[str] | None = "0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # asyncpg 不允许多语句一次 prepare,逐条执行
    op.execute("ALTER TABLE public.user_prefs ALTER COLUMN id TYPE uuid USING id::uuid")
    op.execute("ALTER TABLE public.user_prefs ALTER COLUMN user_id TYPE uuid USING user_id::uuid")
    op.execute(
        "ALTER TABLE public.user_prefs ALTER COLUMN tenant_id TYPE uuid USING tenant_id::uuid"
    )
    op.execute("ALTER TABLE public.user_prefs ALTER COLUMN prefs TYPE jsonb USING prefs::jsonb")


def downgrade() -> None:
    # jsonb→json 无隐式赋值 cast,prefs::text 须再显式 ::json(探针实证)
    op.execute("ALTER TABLE public.user_prefs ALTER COLUMN prefs TYPE json USING prefs::text::json")
    op.execute(
        "ALTER TABLE public.user_prefs ALTER COLUMN tenant_id TYPE varchar(36) USING tenant_id::text"
    )
    op.execute(
        "ALTER TABLE public.user_prefs ALTER COLUMN user_id TYPE varchar(36) USING user_id::text"
    )
    op.execute("ALTER TABLE public.user_prefs ALTER COLUMN id TYPE varchar(36) USING id::text")

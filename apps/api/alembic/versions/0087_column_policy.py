"""列级标签与规则表。"""

from alembic import op

revision = "0087"
down_revision = "0086"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE public.sys_datasource_column_tag (id UUID PRIMARY KEY, tenant_id UUID NOT NULL REFERENCES public.sys_tenant(id), datasource_key VARCHAR(64) NOT NULL, schema_name VARCHAR(64) NOT NULL, table_name VARCHAR(128) NOT NULL, column_name VARCHAR(128) NOT NULL, tags TEXT[] NOT NULL CHECK (cardinality(tags) > 0), created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE (tenant_id, datasource_key, schema_name, table_name, column_name))"
    )
    op.execute(
        "CREATE INDEX idx_column_tag_datasource ON public.sys_datasource_column_tag (tenant_id, datasource_key)"
    )
    op.execute(
        "CREATE TABLE public.sys_datasource_column_rule (id UUID PRIMARY KEY, tenant_id UUID NOT NULL REFERENCES public.sys_tenant(id), datasource_key VARCHAR(64) NOT NULL, name VARCHAR(128) NOT NULL, rule_doc JSONB NOT NULL, status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'DISABLED')), created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
    )
    op.execute(
        "CREATE INDEX idx_column_rule_datasource ON public.sys_datasource_column_rule (tenant_id, datasource_key, status)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE public.sys_datasource_column_rule")
    op.execute("DROP TABLE public.sys_datasource_column_tag")

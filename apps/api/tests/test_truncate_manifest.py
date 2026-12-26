"""测试基建自检:TRUNCATE 清单与迁移后实际表集合的一致性。"""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import TRUNCATED

pytestmark = pytest.mark.asyncio


async def test_truncate_manifest_matches_migrations(session: AsyncSession) -> None:
    """TRUNCATED 清单必须与迁移产出的表集合一致:新增迁移漏登记时在此红,
    防止用例级隔离漏清业务表造成跨用例污染。"""
    rows = await session.execute(
        text(
            "SELECT schemaname || '.' || tablename FROM pg_tables "
            "WHERE schemaname IN ('public', 'control', 'rag') "
            "AND tablename <> 'alembic_version'"
        )
    )
    actual = {r[0] for r in rows}
    manifest = set(TRUNCATED)
    assert actual == manifest, (
        f"TRUNCATE 清单与迁移后实际表不一致;漏登记: {sorted(actual - manifest)},"
        f" 多余: {sorted(manifest - actual)}"
    )

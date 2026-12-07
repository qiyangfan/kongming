"""文档域测试共用的假向量、租户解析与管理员登录夹具。"""

# pyright: reportPrivateUsage=false

from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.seed import seed_all
from kongming.config import get_settings
from tests.test_toolcall import _login


class FakeEmbedder:
    """定维假向量(embedding 出站替换;列迁移 0058 后为 halfvec(2560) 定长)。"""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1] * 2560 for _ in texts]


async def tid_default(session: AsyncSession) -> str:
    """取默认租户主键(文档检索/导入测试共用)。"""
    return str(
        (
            await session.execute(
                text("SELECT id FROM public.sys_tenant WHERE tenant_key='default'")
            )
        ).scalar_one()
    )


async def admin_login(session: AsyncSession, client: AsyncClient) -> str:
    """播种系统种子并返回管理员令牌。"""
    await seed_all(session, get_settings())
    return _login(get_settings().admin_subject)

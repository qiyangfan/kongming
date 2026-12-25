"""租户解析的 HTTP 面(require_tenant 系列;router 层统一入口)。

纯解析 SQL 在 kongming.tenant(领域纯净,禁框架依赖);本模块只补
「None → 403」的 HTTP 形态,13 个 router 的租户守卫由此单点出。
"""

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.tenant import resolve_tenant


async def require_tenant(
    session: AsyncSession, *, user_id: str, tenant_key: str | None
) -> tuple[str, str]:
    """解析当前租户并在无有效租户时抛 403;返回 (tenant_id, tenant_key)。"""
    resolved = await resolve_tenant(session, user_id=user_id, tenant_key=tenant_key)
    if resolved is None:
        raise HTTPException(status_code=403, detail="TENANT_FORBIDDEN") from None
    return resolved


async def require_tenant_id(session: AsyncSession, *, user_id: str, tenant_key: str | None) -> str:
    """同 require_tenant,只要 tenant_id。"""
    tenant_id, _key = await require_tenant(session, user_id=user_id, tenant_key=tenant_key)
    return tenant_id

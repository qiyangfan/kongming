"""文档端点共用的租户解析/数据源校验/实体图数值上限。"""

from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.config import Settings
from kongming.rag.service import RagService, TenantForbidden

if TYPE_CHECKING:
    from kongming.rag.documents_service import EntityGraphLimits


async def doc_tenant(
    session: AsyncSession, svc: RagService, user_id: str, tenant_key: str | None
) -> str:
    """统一 403 映射(document 各端点共用)。"""
    try:
        resolved = await svc.resolve_tenant(user_id, tenant_key)
    except TenantForbidden:
        raise HTTPException(status_code=403, detail="TENANT_FORBIDDEN") from None
    return resolved[0]


async def assert_doc_datasource(
    session: AsyncSession, *, tenant_id: str, datasource_key: str
) -> None:
    """数据源存在+启用+归属校验(伪造同形 400);default 恒可用。"""
    if datasource_key == "default":
        return
    row = (
        (
            await session.execute(
                text(
                    "SELECT status, tenant_id FROM public.sys_datasource WHERE datasource_key = :k"
                ),
                {"k": datasource_key},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None or row["status"] != "ACTIVE" or str(row["tenant_id"]) != tenant_id:
        raise HTTPException(status_code=400, detail="DATASOURCE_INVALID") from None


def entity_graph_limits(settings: Settings) -> "EntityGraphLimits | None":
    """部署开关→实体图数值上限;关闭返回 None(邻居路零存在)。"""
    from kongming.rag.documents_service import EntityGraphLimits

    if not settings.doc_entity_graph_enabled:
        return None
    return EntityGraphLimits(
        seed_limit=settings.doc_entity_graph_seed_limit,
        entity_seed_max=settings.doc_entity_graph_entity_seed_max,
        neighbor_quota=settings.doc_entity_graph_neighbor_quota,
        min_coverage=settings.doc_entity_graph_min_coverage,
    )

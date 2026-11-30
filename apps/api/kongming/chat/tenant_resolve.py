"""X-Tenant-Id 解析(chat 域内共用):显式租户查绑定,缺省取用户默认租户。"""

from kongming.chat.domain_errors import TenantForbidden
from kongming.chat.ports import ChatRepo


async def resolve_tenant(repo: ChatRepo, user_id: str, tenant_key: str | None) -> tuple[str, str]:
    """解析请求租户;未绑定一律 TenantForbidden(与越权同形)。"""
    if tenant_key is not None:
        tenant_id = await repo.find_bound_tenant(user_id=user_id, tenant_key=tenant_key)
        if tenant_id is None:
            raise TenantForbidden(tenant_key)
        return tenant_id, tenant_key
    default = await repo.find_default_tenant(user_id=user_id)
    if default is None:
        raise TenantForbidden("<default>")
    return default

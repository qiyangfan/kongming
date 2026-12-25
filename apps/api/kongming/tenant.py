"""租户解析单一真理源(B1-B10 收口)。

chat/feedback 仓储与 memory/semantic/bot 路由的五处同构 SQL
(显式 X-Tenant-Id 白名单校验 + 缺省默认租户:default 优先、
最早授予、t.id tiebreak)全部收敛到本模块——语义演进
(ACTIVE 过滤/tiebreak)只改一处,防漂移。
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# 缺省租户键:用户无显式租户且无授予时的落点(注册自动绑定/缺省解析优先序)
DEFAULT_TENANT_KEY = "default"


class TenantNotFound(Exception):
    """内部链路租户解析失败(不存在或非 ACTIVE,fail-closed 同形拒绝)。"""


async def bound_tenant_id(session: AsyncSession, *, user_id: str, tenant_key: str) -> str | None:
    """显式租户白名单校验:命中(绑定+ACTIVE)返回 tenant_id,否则 None。"""
    tid = (
        await session.execute(
            text(
                "SELECT t.id FROM public.sys_tenant t"
                " JOIN public.sys_user_tenant ut ON ut.tenant_id = t.id"
                " WHERE t.tenant_key = :k AND ut.user_id = :u AND t.status = 'ACTIVE'"
            ),
            {"k": tenant_key, "u": user_id},
        )
    ).scalar_one_or_none()
    return None if tid is None else str(tid)


async def default_tenant(session: AsyncSession, *, user_id: str) -> tuple[str, str] | None:
    """用户默认租户:default 优先,否则最早授予(multitenant spec);
    返回 (tenant_id, tenant_key);t.id tiebreak 保证同刻双授确定性收口
    (与 datasource 域同名查询逐字同构)。"""
    row = (
        (
            await session.execute(
                text(
                    "SELECT t.id, t.tenant_key FROM public.sys_tenant t"
                    " JOIN public.sys_user_tenant ut ON ut.tenant_id = t.id"
                    " WHERE ut.user_id = :u AND t.status = 'ACTIVE'"
                    " ORDER BY (t.tenant_key = :def) DESC, ut.granted_at ASC, t.id"
                    " LIMIT 1"
                ),
                {"u": user_id, "def": DEFAULT_TENANT_KEY},
            )
        )
        .mappings()
        .one_or_none()
    )
    return None if row is None else (str(row["id"]), str(row["tenant_key"]))


async def resolve_tenant(
    session: AsyncSession, *, user_id: str, tenant_key: str | None
) -> tuple[str, str] | None:
    """显式 key 白名单校验;缺省取默认租户。返回 (tenant_id, tenant_key);
    无有效租户 None(403/400 形态由调用方决定)。"""
    if tenant_key is not None:
        tid = await bound_tenant_id(session, user_id=user_id, tenant_key=tenant_key)
        return None if tid is None else (tid, tenant_key)
    return await default_tenant(session, user_id=user_id)


async def tenant_id_by_key(session: AsyncSession, tenant_key: str) -> str | None:
    """按租户键查启用态租户主键;未命中/非 ACTIVE 返回 None。

    内部调用链(agent 回调、工具链)的 key→id 单源;与 resolve_tenant
    的区别:不查用户绑定,供无用户主体的系统调用使用。
    """
    tid = (
        await session.execute(
            text("SELECT id FROM public.sys_tenant WHERE tenant_key = :k AND status = 'ACTIVE'"),
            {"k": tenant_key},
        )
    ).scalar_one_or_none()
    return None if tid is None else str(tid)


async def tenant_key_by_id(session: AsyncSession, tenant_id: str) -> str | None:
    """按租户主键反查权威 key;未命中返回 None。"""
    key = (
        await session.execute(
            text("SELECT tenant_key FROM public.sys_tenant WHERE id = CAST(:t AS uuid)"),
            {"t": tenant_id},
        )
    ).scalar_one_or_none()
    return None if key is None else str(key)


async def resolve_active_tenant_id(session: AsyncSession, tenant_key: str) -> str:
    """内部防线口径:key 不存在或非 ACTIVE 同形拒绝(TenantNotFound)。

    internal 执行前段与 toolcall 六层防御 L1 共用。
    """
    row = (
        (
            await session.execute(
                text("SELECT id, status FROM public.sys_tenant WHERE tenant_key = :k"),
                {"k": tenant_key},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None or row["status"] != "ACTIVE":
        raise TenantNotFound(tenant_key)
    return str(row["id"])

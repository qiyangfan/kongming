"""列级策略管理路由。"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.deps import CurrentUser, require_perm
from kongming.column_policy.repository import SqlColumnPolicyRepo
from kongming.column_policy.service import ColumnPolicyService
from kongming.datasource.models import DEFAULT_DATASOURCE_KEY
from kongming.db import get_session

router = APIRouter(
    prefix="/system/datasource/{datasource_key}/column-policy", tags=["column-policy"]
)


class _Evictor:
    """列级策略变更后失效执行与目录缓存。"""

    async def __call__(self, datasource_key: str) -> None:
        from kongming.column_policy.catalog import evict_datasource

        await evict_datasource(datasource_key)


def _service(session: AsyncSession) -> ColumnPolicyService:
    return ColumnPolicyService(SqlColumnPolicyRepo(session), _Evictor())


async def _scope(session: AsyncSession, datasource_key: str, tenant_id: str) -> None:
    """校验数据源处于活动状态且属于请求租户。"""
    if datasource_key == DEFAULT_DATASOURCE_KEY:
        found = await session.scalar(
            text("SELECT 1 FROM public.sys_tenant WHERE id=:t AND status='ACTIVE'"),
            {"t": tenant_id},
        )
    else:
        found = await session.scalar(
            text(
                "SELECT 1 FROM public.sys_datasource "
                "WHERE datasource_key=:d AND tenant_id=:t AND status='ACTIVE'"
            ),
            {"d": datasource_key, "t": tenant_id},
        )
    if found is None:
        raise HTTPException(status_code=400, detail="DATASOURCE_INVALID") from None


class TagIn(BaseModel):
    tenant_id: uuid.UUID
    schema_name: str = Field(min_length=1, max_length=64)
    table_name: str = Field(min_length=1, max_length=128)
    column_name: str = Field(min_length=1, max_length=128)
    tags: list[str] = Field(min_length=1, max_length=32)


class RuleIn(BaseModel):
    tenant_id: uuid.UUID
    name: str = Field(min_length=1, max_length=128)
    rule_doc: dict[str, Any]
    max_complexity: int | None = Field(default=None, gt=0, le=2_147_483_647)
    max_in_values: int | None = Field(default=None, gt=0, le=2_147_483_647)


class ColumnTagOut(BaseModel):
    id: uuid.UUID
    schema_name: str
    table_name: str
    column_name: str
    tags: list[str]


class ColumnRuleOut(BaseModel):
    id: uuid.UUID
    name: str
    rule_doc: dict[str, Any]
    max_complexity: int | None
    max_in_values: int | None
    status: Literal["ACTIVE", "DISABLED"]
    created_at: datetime
    updated_at: datetime


class StatusIn(BaseModel):
    tenant_id: uuid.UUID
    status: str = Field(pattern="^(ACTIVE|DISABLED)$")


@router.get(
    "/tags",
    response_model=list[ColumnTagOut],
    dependencies=[Depends(require_perm("system:datasource:manage"))],
)
async def list_tags(
    datasource_key: str,
    tenant_id: Annotated[uuid.UUID, Query()],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ColumnTagOut]:
    """列出指定租户数据源的列标签。"""
    await _scope(session, datasource_key, str(tenant_id))
    return [
        ColumnTagOut.model_validate(item)
        for item in await _service(session).list_tags(str(tenant_id), datasource_key)
    ]


@router.put(
    "/tags", status_code=204, dependencies=[Depends(require_perm("system:datasource:manage"))]
)
async def save_tag(
    datasource_key: str,
    req: TagIn,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    await _scope(session, datasource_key, str(req.tenant_id))
    try:
        await _service(session).save_tag(str(req.tenant_id), datasource_key, req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.delete(
    "/tags/{tag_id}",
    status_code=204,
    dependencies=[Depends(require_perm("system:datasource:manage"))],
)
async def delete_tag(
    datasource_key: str,
    tag_id: uuid.UUID,
    tenant_id: Annotated[uuid.UUID, Query()],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    await _scope(session, datasource_key, str(tenant_id))
    if not await _service(session).delete_tag(str(tenant_id), datasource_key, str(tag_id)):
        raise HTTPException(status_code=404, detail="NOT_FOUND") from None


@router.get(
    "/rules",
    response_model=list[ColumnRuleOut],
    dependencies=[Depends(require_perm("system:datasource:manage"))],
)
async def list_rules(
    datasource_key: str,
    tenant_id: Annotated[uuid.UUID, Query()],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ColumnRuleOut]:
    """列出指定租户数据源的列规则。"""
    await _scope(session, datasource_key, str(tenant_id))
    return [
        ColumnRuleOut.model_validate(item)
        for item in await _service(session).list_rules(str(tenant_id), datasource_key)
    ]


@router.post(
    "/rules", status_code=201, dependencies=[Depends(require_perm("system:datasource:manage"))]
)
async def save_rule(
    datasource_key: str,
    req: RuleIn,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, str]:
    await _scope(session, datasource_key, str(req.tenant_id))
    try:
        rule_id = await _service(session).save_rule(
            str(req.tenant_id),
            datasource_key,
            req.name,
            req.rule_doc,
            req.max_complexity,
            req.max_in_values,
        )
    except ValueError as exc:
        # 中文前缀让前端 detail 直传(英文技术文案单独会被状态码兜底拦截),
        # 引擎校验原因对管理员可见——列规则 spec「校验失败展示引擎拒绝原因」
        raise HTTPException(
            status_code=400, detail=f"COLUMN_RULE_INVALID: 列规则未通过引擎校验:{exc}"
        ) from None
    return {"id": rule_id}


@router.put(
    "/rules/{rule_id}",
    status_code=204,
    dependencies=[Depends(require_perm("system:datasource:manage"))],
)
async def update_rule(
    datasource_key: str,
    rule_id: uuid.UUID,
    req: RuleIn,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """校验并更新列规则。"""
    await _scope(session, datasource_key, str(req.tenant_id))
    try:
        found = await _service(session).update_rule(
            str(req.tenant_id),
            datasource_key,
            str(rule_id),
            req.name,
            req.rule_doc,
            req.max_complexity,
            req.max_in_values,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"COLUMN_RULE_INVALID: 列规则未通过引擎校验:{exc}"
        ) from None
    if not found:
        raise HTTPException(status_code=404, detail="NOT_FOUND") from None


@router.put(
    "/rules/{rule_id}/status",
    status_code=204,
    dependencies=[Depends(require_perm("system:datasource:manage"))],
)
async def set_rule_status(
    datasource_key: str,
    rule_id: uuid.UUID,
    req: StatusIn,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    await _scope(session, datasource_key, str(req.tenant_id))
    if not await _service(session).set_rule_status(
        str(req.tenant_id), datasource_key, str(rule_id), req.status
    ):
        raise HTTPException(status_code=404, detail="NOT_FOUND") from None


@router.delete(
    "/rules/{rule_id}",
    status_code=204,
    dependencies=[Depends(require_perm("system:datasource:manage"))],
)
async def delete_rule(
    datasource_key: str,
    rule_id: uuid.UUID,
    tenant_id: Annotated[uuid.UUID, Query()],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    await _scope(session, datasource_key, str(tenant_id))
    if not await _service(session).delete_rule(str(tenant_id), datasource_key, str(rule_id)):
        raise HTTPException(status_code=404, detail="NOT_FOUND") from None

"""管理台认证路由(/admin-auth)。

独立 OIDC client、state cookie、refresh cookie(`km_admin_refresh`)与
30m 会话;浏览器经管理台同源 `/api` 反代调用。
"""

import logging
from typing import Annotated
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Cookie, Depends, FastAPI, Request, Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse

from kongming.adminauth.provider import AdminKeycloakProvider
from kongming.auth.cookies import clear_cookie, set_oidc_state_cookie, set_refresh_session_cookie
from kongming.auth.deps import AdminUser
from kongming.auth.login_limit import LoginRateLimiter
from kongming.auth.models import MeInfo, RequiredRoleMissing, TokenPair
from kongming.auth.oidc_state import (
    STATE_COOKIE_MAX,
    decode_states,
    encode_states,
    has_state_cookie,
    new_state_cookie_value,
    oldest_state_cookie_name,
    remove_state,
    state_cookie_name,
    state_cookie_names,
)
from kongming.auth.ports import OAuthProvider
from kongming.auth.repository import SqlUnitOfWork
from kongming.auth.service import AuthService
from kongming.auth.stores import RedisOAuthStateStore, RedisRefreshFamilyStore
from kongming.config import get_settings
from kongming.db import get_session

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin-auth", tags=["admin-auth"])

STATE_COOKIE = "km_admin_oidc_state"
_login_limiter = LoginRateLimiter()

_registry: dict[str, OAuthProvider] = {"keycloak": AdminKeycloakProvider()}


def _set_state_cookie(response: Response, cookie_name: str, value: str) -> None:
    """写 OIDC state cookie;start 与 callback 共用 cookie 属性。"""
    set_oidc_state_cookie(response, cookie_name=cookie_name, value=value)


def _set_refresh_cookie(response: Response, refresh: str) -> None:
    s = get_settings()
    set_refresh_session_cookie(
        response,
        cookie_name=s.admin_cookie_name,
        value=refresh,
        max_age_sec=s.admin_session_ttl_sec,
        force_secure_in_prod=True,
    )


async def get_admin_auth_service(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AuthService:
    from kongming.redis_client import get_redis

    redis = get_redis()
    s = get_settings()
    return AuthService(
        SqlUnitOfWork(session),
        families=RedisRefreshFamilyStore(redis),
        states=RedisOAuthStateStore(redis),
        settings=s,
        registry=_registry,
        refresh_ttl_sec=s.admin_session_ttl_sec,
        access_ttl_sec=s.admin_access_ttl_sec,
        surface="admin",
        absolute_ttl_sec=s.admin_session_ttl_sec,
    )


Service = Annotated[AuthService, Depends(get_admin_auth_service)]


class CallbackIn(BaseModel):
    code: str
    state: str


class TokenPairOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"  # noqa: S105 —— 固定字面量,非密钥


class StartOut(BaseModel):
    authorize_url: str


class TenantRefOut(BaseModel):
    tenant_key: str
    tenant_name: str


class MeOut(BaseModel):
    user_id: str
    username: str
    nickname: str
    role_keys: list[str]
    perm_codes: list[str]
    tenants: list[TenantRefOut]


def _pair_out(pair: TokenPair) -> TokenPairOut:
    return TokenPairOut(access_token=pair.access_token, refresh_token=pair.refresh_token)


def _me_out(info: MeInfo) -> MeOut:
    return MeOut(
        user_id=info.user_id,
        username=info.username,
        nickname=info.nickname,
        role_keys=info.role_keys,
        perm_codes=info.perm_codes,
        tenants=[
            TenantRefOut(tenant_key=t.tenant_key, tenant_name=t.tenant_name) for t in info.tenants
        ],
    )


@router.get("/{provider}/start", response_model=StartOut)
async def admin_start(
    provider: str, request: Request, response: Response, svc: Service
) -> StartOut | JSONResponse:
    s = get_settings()
    client = request.client.host if request.client else "unknown"
    if not _login_limiter.allow(client, s.auth_login_rate_per_minute):
        return JSONResponse(status_code=429, content={"detail": "登录发起过于频繁,请稍后再试"})
    url = await svc.oauth_start(provider)
    state = parse_qs(urlparse(url).query).get("state", [""])[0]
    if state:
        states = decode_states(request.cookies.get(STATE_COOKIE))
        _set_state_cookie(response, STATE_COOKIE, encode_states([*states, state]))
        if len(state_cookie_names(request.cookies, STATE_COOKIE)) >= STATE_COOKIE_MAX:
            oldest = oldest_state_cookie_name(request.cookies, STATE_COOKIE)
            if oldest is not None:
                clear_cookie(response, cookie_name=oldest)
        _set_state_cookie(
            response,
            state_cookie_name(STATE_COOKIE, state),
            new_state_cookie_value(state),
        )
    return StartOut(authorize_url=url)


@router.post("/{provider}/callback", response_model=TokenPairOut)
async def admin_callback(
    provider: str,
    req: CallbackIn,
    request: Request,
    response: Response,
    svc: Service,
    state_cookie: Annotated[str | None, Cookie(alias=STATE_COOKIE)] = None,
) -> TokenPairOut:
    if not svc.has_provider(provider):
        from kongming.auth.models import ProviderNotFound

        raise ProviderNotFound("provider 不存在或未配置")
    individual_cookie = has_state_cookie(request.cookies, STATE_COOKIE, req.state)
    remaining = remove_state(decode_states(state_cookie), req.state)
    if not individual_cookie and remaining is None:
        from kongming.auth.models import StateInvalid

        raise StateInvalid("state 未绑定当前浏览器")
    pair = await svc.oauth_callback(provider, req.code, req.state)
    if individual_cookie:
        clear_cookie(response, cookie_name=state_cookie_name(STATE_COOKIE, req.state))
    if remaining is not None:
        if remaining:
            _set_state_cookie(response, STATE_COOKIE, encode_states(remaining))
        else:
            clear_cookie(response, cookie_name=STATE_COOKIE)
    _set_refresh_cookie(response, pair.refresh_token)
    return _pair_out(pair)


@router.post("/refresh", response_model=TokenPairOut)
async def admin_refresh(
    request: Request,
    response: Response,
    svc: Service,
) -> TokenPairOut:
    from kongming.auth.models import TokenInvalid

    refresh_cookie = request.cookies.get(get_settings().admin_cookie_name)
    if not refresh_cookie:
        raise TokenInvalid("refresh token 缺失")
    pair = await svc.refresh(refresh_cookie)
    _set_refresh_cookie(response, pair.refresh_token)
    return _pair_out(pair)


@router.post("/logout", status_code=204)
async def admin_logout(
    request: Request,
    response: Response,
    svc: Service,
) -> Response:
    await svc.logout(request.cookies.get(get_settings().admin_cookie_name) or "")
    clear_cookie(response, cookie_name=get_settings().admin_cookie_name)
    response.status_code = 204
    return response


@router.post("/logout/sso")
async def admin_logout_sso(
    request: Request, response: Response, svc: Service
) -> dict[str, str | None]:
    target = await svc.logout_sso(request.cookies.get(get_settings().admin_cookie_name) or "")
    clear_cookie(response, cookie_name=get_settings().admin_cookie_name)
    return {"redirect_url": target}


@router.get("/me", response_model=MeOut)
async def admin_me(user: AdminUser, svc: Service) -> MeOut:
    return _me_out(await svc.me(user.user_id))


def register_adminauth_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequiredRoleMissing)
    async def _(_: Request, e: RequiredRoleMissing) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(e)})

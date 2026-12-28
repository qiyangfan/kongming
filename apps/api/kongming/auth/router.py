"""认证路由(ADR-003、ADR-0010)。

孔明不提供本地账密登录:登录入口只有Keycloak OIDC;后端仍在联邦回调后签发本地
会话令牌,路由只返回 JSON。"""

import logging
from typing import Annotated
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Cookie, FastAPI, Request, Response
from pydantic import BaseModel
from starlette.responses import JSONResponse

from kongming.auth.cookies import clear_cookie, set_oidc_state_cookie, set_refresh_session_cookie
from kongming.auth.deps import CurrentUser, Service
from kongming.auth.login_limit import LoginRateLimiter
from kongming.auth.models import (
    AccountDisabled,
    AuthError,
    MeInfo,
    ProviderNotFound,
    StateInvalid,
    TokenInvalid,
    TokenPair,
)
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
from kongming.config import get_settings

router = APIRouter(prefix="/auth", tags=["auth"])

logger = logging.getLogger(__name__)


# ---- 传输模型 ----


REFRESH_COOKIE = "km_refresh"
STATE_COOKIE = "km_oidc_state"

_login_limiter = LoginRateLimiter()


def _set_state_cookie(response: Response, cookie_name: str, value: str) -> None:
    """写 OIDC state cookie;start 与 callback 共用 cookie 属性。"""
    set_oidc_state_cookie(response, cookie_name=cookie_name, value=value)


class CallbackRequest(BaseModel):
    code: str
    state: str


class TokenPairOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"  # noqa: S105 —— 固定字面量,非密钥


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


class ProviderOption(BaseModel):
    provider: str
    display_name: str


class OptionsOut(BaseModel):
    providers: list[ProviderOption]


class StartOut(BaseModel):
    authorize_url: str


def _pair_out(pair: TokenPair) -> TokenPairOut:
    return TokenPairOut(
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
    )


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


# ---- 端点 ----


def _set_refresh_cookie(response: Response, refresh: str) -> None:
    s = get_settings()
    set_refresh_session_cookie(
        response,
        cookie_name=REFRESH_COOKIE,
        value=refresh,
        max_age_sec=s.refresh_token_ttl_sec,
    )


def _clear_refresh_cookie(response: Response) -> None:
    clear_cookie(response, cookie_name=REFRESH_COOKIE)


@router.post("/refresh", response_model=TokenPairOut)
async def refresh(
    response: Response,
    svc: Service,
    refresh_cookie: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
) -> TokenPairOut:
    # 刷新令牌只认 HttpOnly cookie(与锦官同构):不放 body——那会让令牌流经 JS 可达处,
    # 且历史上正因「后端要求 body、前端只发 cookie」的空 body 之争,刷新页面即登出
    if not refresh_cookie:
        raise TokenInvalid("refresh token 缺失")
    pair = await svc.refresh(refresh_cookie)
    _set_refresh_cookie(response, pair.refresh_token)
    return _pair_out(pair)


@router.post("/logout", status_code=204)
async def logout(
    response: Response,
    svc: Service,
    refresh_cookie: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
) -> Response:
    await svc.logout(refresh_cookie or "")
    _clear_refresh_cookie(response)
    response.status_code = 204
    return response


@router.post("/logout/sso")
async def logout_sso(
    response: Response,
    svc: Service,
    refresh_cookie: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
) -> dict[str, str | None]:
    target = await svc.logout_sso(refresh_cookie or "")
    _clear_refresh_cookie(response)
    return {"redirect_url": target}


@router.get("/me", response_model=MeOut)
async def me(user: CurrentUser, svc: Service) -> MeOut:
    return _me_out(await svc.me(user.user_id))


@router.get("/options", response_model=OptionsOut)
async def options(svc: Service) -> OptionsOut:
    return OptionsOut(
        providers=[ProviderOption(provider=k, display_name=n) for k, n in svc.oauth_options()]
    )


@router.get("/{provider}/start", response_model=StartOut)
async def oauth_start(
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
async def oauth_callback(
    provider: str,
    req: CallbackRequest,
    request: Request,
    response: Response,
    svc: Service,
    state_cookie: Annotated[str | None, Cookie(alias=STATE_COOKIE)] = None,
) -> TokenPairOut:
    if not svc.has_provider(provider):
        raise ProviderNotFound("provider 不存在或未配置")
    individual_cookie = has_state_cookie(request.cookies, STATE_COOKIE, req.state)
    remaining = remove_state(decode_states(state_cookie), req.state)
    if not individual_cookie and remaining is None:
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


# ---- 领域错误 → 状态码统一映射(router 唯一的规则) ----


def register_auth_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AccountDisabled)
    async def _(_: Request, e: AccountDisabled) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": "账号已禁用"})

    @app.exception_handler(TokenInvalid)
    async def _(_: Request, e: TokenInvalid) -> JSONResponse:
        return JSONResponse(status_code=401, content={"detail": str(e) or "令牌无效或已失效"})

    @app.exception_handler(StateInvalid)
    async def _(_: Request, e: StateInvalid) -> JSONResponse:
        return JSONResponse(status_code=401, content={"detail": str(e) or "state 无效或已过期"})

    @app.exception_handler(ProviderNotFound)
    async def _(_: Request, e: ProviderNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(e)})

    @app.exception_handler(AuthError)
    async def _(_: Request, e: AuthError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(e)})

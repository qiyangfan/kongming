"""OIDC 会话 cookie 工厂:auth 与 adminauth 两个路由面的共用写/清实现。

两域差异全部参数化(cookie 名来源、TTL、Secure 策略);admin 的
「生产环境恒 Secure」硬化在此单点保留,两域行为由各自 router 决定。
"""

from fastapi import Response

from kongming.config import get_settings


def set_oidc_state_cookie(
    response: Response,
    *,
    cookie_name: str,
    value: str,
) -> None:
    """写 OIDC state cookie(短时效、防 CSRF;start 与 callback 共用)。"""
    s = get_settings()
    response.set_cookie(
        cookie_name,
        value,
        max_age=s.auth_state_ttl_sec,
        httponly=True,
        secure=s.auth_cookie_secure,
        samesite="lax",
        # 前端统一经 /api 前缀调用(dev 由 Vite 代理重写),cookie 须同时覆盖 /auth 与 /api/auth。
        path="/",
    )


def set_refresh_session_cookie(
    response: Response,
    *,
    cookie_name: str,
    value: str,
    max_age_sec: int,
    # 管理台会话生产恒 Secure(不依赖部署是否记得打开 auth_cookie_secure)
    force_secure_in_prod: bool = False,
) -> None:
    """写 refresh 会话 cookie;admin 面传 force_secure_in_prod=True 保留硬化。"""
    s = get_settings()
    response.set_cookie(
        cookie_name,
        value,
        max_age=max_age_sec,
        httponly=True,
        secure=s.auth_cookie_secure or (force_secure_in_prod and s.environment == "prod"),
        samesite="lax",
        # 同上:前端以 /api 前缀调用,路径必须覆盖 /api。
        path="/",
    )


def clear_cookie(response: Response, *, cookie_name: str) -> None:
    """清除会话 cookie(path 与写入时一致,否则浏览器不删)。"""
    response.delete_cookie(cookie_name, path="/")

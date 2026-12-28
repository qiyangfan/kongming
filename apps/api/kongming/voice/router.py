"""语音通话路由:建交通话(牵线)、挂断;文字事件通道(WebSocket)在状态机接线后挂载。

鉴权复用权限点 chat:execute(不新增);WebSocket 带不了自定义请求头,凭一次性
票据鉴权(D8),路由鉴权守卫不覆盖 WebSocket,票据语义有独立测试守护。
"""

import contextlib
import logging
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel

from kongming.auth.deps import CurrentUser, require_perm
from kongming.chat.dependencies import (
    get_tickets_store,
    get_voice_registry,
    get_voice_service,
)
from kongming.db import get_sessionmaker
from kongming.tenant import resolve_tenant
from kongming.voice.channel import (
    CallTurnBinding,
    close_out,
    dispatch_command,
    pop_channel,
    pump_channel,
    register_channel,
)
from kongming.voice.errors import (
    AdmissionUnavailable,
    ConcurrencyFull,
    DeploymentDailyLimitExceeded,
    OfferInvalid,
    RateLimited,
    SignalingFailed,
    UserCallConflict,
    UserDailyLimitExceeded,
    VoiceError,
    VoiceNotEnabled,
)
from kongming.voice.service import OFFER_MAX_BYTES, VoiceService
from kongming.voice.state_machine import (
    CallStateMachine,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/voice", tags=["voice"])


class VoiceEstablishOut(BaseModel):
    """建交通话响应:连接应答、一次性通道票据与通话标识。"""

    answer: str
    ticket: str
    call_id: str


class VoiceCapabilityOut(BaseModel):
    """通话能力探测响应。"""

    enabled: bool


class VoiceHangUpOut(BaseModel):
    """挂断响应。"""

    ok: bool


# 类型别名以大写开头(PEP 8;pyright 禁止小写/下划线变量进类型表达式)
VoiceServiceDep = Annotated[VoiceService, Depends(get_voice_service)]

# 领域错误到 HTTP 的单一映射:新增错误只改这里,不在路由堆 except 分支
_VOICE_HTTP_ERRORS: dict[type[VoiceError], tuple[int, str]] = {
    VoiceNotEnabled: (503, "VOICE_NOT_ENABLED"),
    OfferInvalid: (400, "VOICE_OFFER_INVALID"),
    RateLimited: (429, "VOICE_RATE_LIMITED"),
    UserDailyLimitExceeded: (429, "VOICE_DAILY_LIMIT"),
    DeploymentDailyLimitExceeded: (429, "VOICE_BUSY"),
    UserCallConflict: (409, "VOICE_CALL_EXISTS"),
    ConcurrencyFull: (409, "VOICE_BUSY"),
    AdmissionUnavailable: (503, "VOICE_UNAVAILABLE"),
    SignalingFailed: (502, "VOICE_SIGNALING_FAILED"),
}


@router.post(
    "/calls",
    response_model=VoiceEstablishOut,
    dependencies=[Depends(require_perm("chat:execute"))],
)
async def establish_call(
    request: Request,
    user: CurrentUser,
    svc: VoiceServiceDep,
    x_tenant_id: Annotated[str | None, Header()] = None,
) -> VoiceEstablishOut:
    """建交通话:body 为浏览器生成的实时连接请求(SDP offer 文本),原样转发牵线。

    返回连接应答与一次性通道票据;模型服务密钥与内部接入地址不出现在任何
    下发给浏览器的内容中(ADR-013)。
    """
    if not svc.enabled():
        raise HTTPException(status_code=503, detail="VOICE_NOT_ENABLED")
    offer = await _read_offer_limited(request)
    resolved = await _resolve_tenant(user.user_id, x_tenant_id)
    if resolved is None:
        raise HTTPException(status_code=403, detail="TENANT_FORBIDDEN")
    try:
        answer, ticket = await svc.establish(
            user_id=user.user_id, tenant_key=resolved[1], offer=offer
        )
    except VoiceError as e:
        status, detail = _VOICE_HTTP_ERRORS.get(type(e), (500, "VOICE_INTERNAL"))
        raise HTTPException(status_code=status, detail=detail) from None
    return VoiceEstablishOut(answer=answer.decode(), ticket=ticket.token, call_id=ticket.call_id)


async def _resolve_tenant(user_id: str, tenant_key: str | None) -> tuple[str, str] | None:
    """独立短会话解析租户:不把请求作用域会话带过慢上传与上游牵线。

    解析口径单源在 kongming.tenant;这里因生命周期(独立短会话)不共用
    require_tenant,只共用底层 resolve_tenant。
    """
    async with get_sessionmaker()() as session:
        return await resolve_tenant(session=session, user_id=user_id, tenant_key=tenant_key)


async def _read_offer_limited(request: Request) -> bytes:
    """流式读取连接请求并守住大小上限:先读后判会把超大 body 全量留在内存。"""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > OFFER_MAX_BYTES:
            raise HTTPException(status_code=400, detail="VOICE_OFFER_INVALID")
        chunks.append(chunk)
    return b"".join(chunks)


@router.delete(
    "/calls/{call_id}",
    response_model=VoiceHangUpOut,
    dependencies=[Depends(require_perm("chat:execute"))],
)
async def hang_up(call_id: str, user: CurrentUser, svc: VoiceServiceDep) -> VoiceHangUpOut:
    """挂断:仅本人可挂;结束通话并关闭其文字事件通道(不让已释放的通话继续可用)。"""
    session = svc.calls.get(call_id)
    if session is None or session.user_id != user.user_id:
        raise HTTPException(status_code=404, detail="NOT_FOUND")
    await svc.end_call(session, end_reason="hung_up")
    channel = pop_channel(call_id)
    if channel is not None:
        with contextlib.suppress(Exception):
            await channel.close(code=1000)
    return VoiceHangUpOut(ok=True)


@router.get(
    "/calls/capability",
    response_model=VoiceCapabilityOut,
    dependencies=[Depends(require_perm("chat:execute"))],
)
async def call_capability(svc: VoiceServiceDep) -> VoiceCapabilityOut:
    """通话能力探测:页面加载时据此决定入口是否出现(未配置即无入口)。

    探测端点本身返回 200 加显式启用位——若它也 503,页面就无法区分
    「未启用」与「探测失败」,入口不出现便无从实现。
    """
    return VoiceCapabilityOut(enabled=svc.enabled())


# ============ 文字事件通道(WebSocket,只做收发转交;D11 适配层薄) ============
# 泵/指令分发/终态等待/收口在 channel.py(传输编排面);本文件持端点声明。


def _ticket_from_subprotocol(websocket: "WebSocket") -> str:
    """取 WebSocket 子协议里的票据(浏览器可用协议头传票据,避免落访问日志 URL)。"""
    raw = websocket.headers.get("sec-websocket-protocol", "")
    for part in raw.split(","):
        value = part.strip()
        if value:
            return value
    return ""


@router.websocket("/calls/channel")
async def call_channel(
    websocket: "WebSocket",
    svc: VoiceServiceDep,
    ticket: Annotated[str | None, Query(min_length=1)] = None,
) -> None:
    """文字事件通道:浏览器把模型会话事件原样转给后端,后端指示转发的再发回。

    凭一次性票据鉴权:优先取子协议,缺失时回退 query(兼容一版);票据复用/
    通话不在途一律直接关闭,不泄露通话是否存在。协议决策全部在后端状态机。
    """
    registry = get_voice_registry()
    header_ticket = _ticket_from_subprotocol(websocket)
    if header_ticket:
        # 回选客户端提供的子协议;协议值只承载一次性票据,不参与业务语义
        await websocket.accept(subprotocol=header_ticket)
        effective_ticket = header_ticket
    else:
        await websocket.accept()
        effective_ticket = ticket or ""
    consumed = await get_tickets_store().consume(effective_ticket) if effective_ticket else None
    if consumed is None:
        await websocket.close(code=4401)
        return
    session = svc.calls.get(consumed.call_id)
    if session is None or session.user_id != consumed.user_id:
        await websocket.close(code=4404)
        return
    register_channel(consumed.call_id, websocket)
    machine = CallStateMachine(
        session,
        binding=CallTurnBinding(registry, session),
        tool_name="ask_kongming",
        max_call_seconds=svc.max_call_seconds,
        model=svc.model,
    )
    try:
        for command in machine.on_channel_open():
            await dispatch_command(machine, websocket, registry, command)
        await pump_channel(machine, websocket, registry, svc)
    except WebSocketDisconnect as e:
        log.info("语音通道断开 call_id=%s code=%s", consumed.call_id, e.code)
    finally:
        pop_channel(consumed.call_id)
        await close_out(svc, machine, consumed.call_id)

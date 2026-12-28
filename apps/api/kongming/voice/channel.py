"""文字事件通道:WebSocket 泵与终态编排(传输编排面,端点声明在 router)。

职责:模型事件接收/帧上限/静默墙钟检查、状态机指令执行(发浏览器/发模型/
取消在途轮)、终态等待回填、通道收口与挂断关闭。协议决策全部在状态机
(state_machine);本模块只搬运。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any, cast

from fastapi import WebSocket

from kongming.background import spawn_background
from kongming.chat.dependencies import get_turn_canceler, get_voice_registry
from kongming.voice.models import CallSession
from kongming.voice.service import VoiceService
from kongming.voice.state_machine import (
    BrowserSend,
    CallStateMachine,
    Command,
    ModelSend,
    TurnCancel,
)

log = logging.getLogger(__name__)

_TURN_BIND_WAIT_SEC = 5.0

# 静默通话的墙钟检查粒度:时长上限的收口不依赖模型事件驱动(双方都不出声也要到点收口)
_CALL_TICK_SEC = 30.0

# 单帧上限:正常最大事件是 session.updated 回显(工具与指令,几 KB);64KB 留足余量
_EVENT_MAX_BYTES = 64 * 1024

# 在途通道表:挂断端点据此关闭仍开着的文字事件通道(单节点内存表,与通话表同前提)
_CHANNELS: dict[str, WebSocket] = {}


def register_channel(call_id: str, websocket: WebSocket) -> None:
    """登记在途通道(通道打开时)。"""
    _CHANNELS[call_id] = websocket


def pop_channel(call_id: str) -> WebSocket | None:
    """摘除并返回在途通道(挂断/收口时;无通道返回 None)。"""
    return _CHANNELS.pop(call_id, None)


def parse_event(raw: str) -> dict[str, Any] | None:
    """解析模型事件 JSON 对象;非法载荷或非对象返回 None(跳帧不断通道)。"""
    try:
        loaded = json.loads(raw)
    except ValueError:
        return None
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else None


class CallTurnBinding:
    """签发关联字段时并入通话会话上下文(状态机只要新令牌,注册表需要本人与通话)。"""

    def __init__(self, registry: Any, session: CallSession) -> None:
        self._registry = registry
        self._session = session

    def new_turn_token(self) -> str:
        return cast(
            "str",
            self._registry.issue(user_id=self._session.user_id, call_id=self._session.call_id),
        )


class _DeadWebSocket:
    """通道断开后的空端点:send 静默丢弃(结束通知无处送达)。"""

    async def send_json(self, payload: dict[str, Any]) -> None:
        return None


async def dispatch_command(
    machine: CallStateMachine,
    websocket: Any,  # 仅要求 send_json(真通道或断开后的空端点)
    registry: Any,
    command: Command,
) -> None:
    """执行状态机指令:发浏览器、发模型(搬运)、取消在途轮。"""
    if isinstance(command, ModelSend):
        await websocket.send_json({"type": "model.send", "payload": command.payload})
    elif isinstance(command, BrowserSend):
        await websocket.send_json(command.payload)
    else:
        await _cancel_turn(machine.session.user_id, command.trace_id)


async def pump_channel(
    machine: CallStateMachine,
    websocket: WebSocket,
    registry: Any,
    svc: VoiceService,
) -> None:
    """通道消息循环:接收模型事件并驱动状态机,无事件时按粒度检查墙钟上限。"""
    while True:
        try:
            raw = await asyncio.wait_for(websocket.receive_text(), timeout=_CALL_TICK_SEC)
        except TimeoutError:
            # 静默通话(双方都不出声)没有模型事件可驱动墙钟检查:到点主动收口
            if await expire_if_due(machine, websocket, registry, svc):
                return
            continue
        if len(raw.encode("utf-8")) > _EVENT_MAX_BYTES:
            # 超限帧不是合法模型事件:关闭 1009 并走正常收口
            await websocket.close(code=1009)
            return
        event = parse_event(raw)
        if event is None:
            continue
        if await run_model_event(machine, websocket, registry, svc, event):
            return


async def close_out(svc: VoiceService, machine: CallStateMachine, call_id: str) -> None:
    """通道收口:结束通知尽力而为;清理关联字段;落通话审计。"""
    dead = _DeadWebSocket()
    for command in machine.on_channel_closed():
        with contextlib.suppress(Exception):
            await dispatch_command(machine, dead, get_voice_registry(), command)
    get_voice_registry().drop_call(call_id=call_id)
    await svc.end_call(machine.session, end_reason="channel_closed")


async def run_model_event(
    machine: CallStateMachine,
    websocket: Any,
    registry: Any,
    svc: VoiceService,
    event: dict[str, Any],
) -> bool:
    """处理一条模型事件;返回是否已收口(到时长上限)。"""
    etype = event.get("type")
    if etype == "error":
        log.warning(
            "语音模型返回错误 call_id=%s error=%s", machine.session.call_id, event.get("error")
        )
    elif etype == "session.updated":
        # 回显即服务端确认:把实际生效的断句参数与音色记进日志,便于核对配置是否被接受
        session_cfg = event.get("session")
        session_cfg = cast("dict[str, Any]", session_cfg) if isinstance(session_cfg, dict) else {}
        audio_cfg = session_cfg.get("audio")
        audio_cfg = cast("dict[str, Any]", audio_cfg) if isinstance(audio_cfg, dict) else {}
        output_cfg = audio_cfg.get("output")
        output_cfg = cast("dict[str, Any]", output_cfg) if isinstance(output_cfg, dict) else {}
        log.info(
            "语音会话配置已确认 call_id=%s turn_detection=%s voice=%s",
            machine.session.call_id,
            session_cfg.get("turn_detection"),
            output_cfg.get("voice") or session_cfg.get("voice"),
        )
        log.info("语音模型事件 call_id=%s type=%s", machine.session.call_id, etype)
    elif etype in (
        "session.created",
        "input_audio_buffer.speech_started",
        "input_audio_buffer.speech_stopped",
        "response.created",
        "response.done",
        "response.output_item.done",
        "response.function_call_arguments.done",
    ):
        log.info("语音模型事件 call_id=%s type=%s", machine.session.call_id, etype)
    for command in machine.on_model_event(event):
        if isinstance(command, BrowserSend) and command.payload.get("type") == "turn.request":
            log.info(
                "语音触发问答 call_id=%s round=%s question_len=%s",
                machine.session.call_id,
                machine.session.rounds,
                len(str(command.payload.get("question") or "")),
            )
            await websocket.send_json(command.payload)
            _spawn_terminal_waiter(machine, websocket, command.payload["token"])
            continue
        if isinstance(command, TurnCancel):
            # 顶替旧轮时的取消异步执行,不阻塞新一轮 turn.request 下发与通道收发
            _spawn_turn_cancel(machine.session.user_id, command.trace_id)
            continue
        await dispatch_command(machine, websocket, registry, command)
    return await expire_if_due(machine, websocket, registry, svc)


async def expire_if_due(
    machine: CallStateMachine,
    websocket: Any,
    registry: Any,
    svc: VoiceService,
) -> bool:
    """墙钟到期收口:取消在途轮 + 结束通知并关闭通道(4429);审计按达时长上限。"""
    if not machine.tick(time.monotonic()):
        return False
    for command in machine.on_expiration():
        # 结束通知尽力送达;发送失败不改变已到期的终态
        with contextlib.suppress(Exception):
            await dispatch_command(machine, websocket, registry, command)
    # 通道断开路径也会调 end_call,但本次收口原因必须先落定,否则审计会记成通道断开
    await svc.end_call(machine.session, end_reason="max_duration")
    with contextlib.suppress(Exception):
        await websocket.close(code=4429)
    return True


async def _cancel_turn(user_id: str, trace_id: str) -> None:
    """调用注入的问答取消端口;失败只记日志不向上传播。"""
    canceler = get_turn_canceler()
    if canceler is None:
        return
    try:
        # pylint: disable-next=not-callable  # 运行期由 lifespan 经 install_turn_canceler 注入
        await canceler(user_id, trace_id)
    except Exception:
        log.exception("在途轮取消失败 trace_id=%s", trace_id)


def _spawn_turn_cancel(user_id: str, trace_id: str) -> None:
    """后台取消被顶替的旧轮(通道收口仍同步等待取消完成)。"""
    task = spawn_background(_cancel_turn(user_id, trace_id))

    def _on_done(t: asyncio.Task[None]) -> None:
        if t.exception() is not None:
            log.warning("在途轮后台取消异常", exc_info=t.exception())

    task.add_done_callback(_on_done)


def _spawn_terminal_waiter(
    machine: CallStateMachine,
    websocket: WebSocket,
    token: str,
) -> None:
    """等问答侧绑定与终态,回填命令执行(后台任务;通道断开时静默收场)。"""

    async def _wait() -> None:
        registry = get_voice_registry()
        try:
            trace_id = await registry.wait_bound(token=token, timeout_sec=_TURN_BIND_WAIT_SEC)
            if trace_id is None:
                # 绑定超时/未发起:立即清理占位并按失败回填,避免永等未触发的终态事件
                registry.drop(token=token)
                outcome: object | None = {"verdict": "FAILED"}
            else:
                if machine.pending_token == token:
                    machine.attach_inflight(trace_id=trace_id)
                # 终态等待以通话剩余时长为上限:问答侧长时间无终态时按失败收口,
                # 不与墙钟收口(expire_if_due)争抢同一轮回填
                timeout_sec = machine.remaining_seconds(time.monotonic())
                outcome = await registry.wait_terminal(token=token, timeout_sec=timeout_sec)
                if outcome is None:
                    outcome = {"verdict": "FAILED"}
            for command in machine.on_turn_terminal_for(
                token,
                cast("dict[str, Any]", outcome),
                original_call_invalid=machine.original_call_invalid,
            ):
                # 通道断开:回填失败不影响已落库结果
                with contextlib.suppress(Exception):
                    await dispatch_command(machine, websocket, registry, command)
        finally:
            # 终态已回填或通道已断,关联字段不再需要;及时释放结果行内存
            registry.drop(token=token)

    task = spawn_background(_wait())

    def _on_wait_done(t: asyncio.Task[None]) -> None:
        if t.exception() is not None:
            log.warning("终态等待任务异常", exc_info=t.exception())

    task.add_done_callback(_on_wait_done)

"""问答前段:租户/数据源/会话准备、USER 消息落库、记忆旁路与输入护栏。

同步(query)与流式(start_stream)共用唯一前段实现;编排门面在 service。
"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kongming.chat.agent_client import AgentReply
from kongming.chat.domain_errors import (
    AttachmentNotFound,
    InvalidDatasource,
    SessionNotFound,
)
from kongming.chat.results import ChatOutcome
from kongming.chat.stream_runner import PreparedQuery
from kongming.chat.tenant_resolve import resolve_tenant
from kongming.datasource.models import DEFAULT_DATASOURCE_KEY
from kongming.trace import ensure_trace_id, new_trace_id, set_trace_id

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from kongming.chat.agent_client import AgentReply
    from kongming.chat.ports import ChatRepo as _ChatRepo
    from kongming.chat.results import ChatOutcome as _ChatOutcome
    from kongming.chat.service import ServicePorts
    from kongming.rag.ports import QueryHistoryWriter as _QueryHistoryWriter

log = logging.getLogger(__name__)

SESSION_TITLE_LEN = 30  # 标题=首问前 30 字符(chat spec)
HISTORY_FILL_LIMIT = 5  # 后端补全最近 5 条 user 问句


@dataclass(frozen=True)
class AskRequest:
    """护栏放行后的本轮问句与编排选项(同步/流式共用)。"""

    user_id: str
    question: str
    orig_question: str
    persist: bool
    datasource_key: str
    agent_mode: str
    eff_history: list[str]


@dataclass(frozen=True)
class _TurnContext:
    """前段已解析出的本轮上下文(写入 USER 消息所需字段)。"""

    tenant_id: str
    resolved_key: str
    sid: str | None
    user_id: str
    question: str
    persist: bool
    history: list[str]
    datasource_key: str
    attachment_ids: list[str] | None


class QueryPrepMixin:
    """问答前段用例(组合进 ChatService;终态落库走 service._finalize_reply)。

    宿主面以 TYPE_CHECKING 声明承载类型检查,运行时由 ChatService 提供。"""

    if TYPE_CHECKING:
        _ports: ServicePorts

        def _finalize_reply(
            self,
            *,
            reply: AgentReply,
            sid: str | None,
            tenant_id: str,
            datasource_key: str,
            question: str,
            persist: bool,
            repo: _ChatRepo,
            history_writer: _QueryHistoryWriter | None,
            trace_id: str = "",
            user_id: str = "",
            attachments: list[dict[str, object]] | None = None,
            stage_trace: list[dict[str, object]] | None = None,
        ) -> Awaitable[_ChatOutcome]: ...

    async def _prepare_query(
        self,
        *,
        user_id: str,
        tenant_key: str | None,
        question: str,
        session_id: str | None,
        persist: bool,
        history: list[str],
        datasource_key: str,
        attachment_ids: list[str] | None = None,
        streaming: bool = False,
    ) -> PreparedQuery:
        """问答前段(同步/流式共用唯一实现):租户→数据源预检→会话→history→
        trace_id;USER 消息落库也在此(流式路径须在 SSE 响应开始前完成)。
        streaming=True 时与 USER 行同事务插轮状态行(同步路径不建行)。"""
        # 入参 history 防御性截断统一收口在此(路由层直传,不再各自切片);
        # 与 HISTORY_FILL_LIMIT(后端补全上限)同值不同语义,勿混用
        history = history[-HISTORY_FILL_LIMIT:]
        tenant_id, resolved_key = await resolve_tenant(self._ports.repo, user_id, tenant_key)
        await self._check_cost(tenant_id=tenant_id, user_id=user_id)
        await self._require_ds_usable(datasource_key, tenant_id)
        sid = await self._resolve_session(
            user_id=user_id,
            tenant_id=tenant_id,
            question=question,
            session_id=session_id,
            persist=persist,
            datasource_key=datasource_key,
        )
        return await self._record_user_turn(
            _TurnContext(
                tenant_id=tenant_id,
                resolved_key=resolved_key,
                sid=sid,
                user_id=user_id,
                question=question,
                persist=persist,
                history=history,
                datasource_key=datasource_key,
                attachment_ids=attachment_ids,
            ),
            streaming=streaming,
        )

    async def _check_cost(self, *, tenant_id: str, user_id: str) -> None:
        """成本双闸(速率+配额):租户解析后、烧 LLM 前 fail-fast;未配置则跳过。"""
        if self._ports.cost_gate is not None:
            await self._ports.cost_gate.check_login(tenant_id=tenant_id, user_id=user_id)

    async def _require_ds_usable(self, datasource_key: str, tenant_id: str) -> None:
        """数据源预检/复校共用:非内置源校验存在+启用+归属,不足即 InvalidDatasource
        (防 key 探测;入口预检不触 Agent、连接信息留在控制面,ADR-002)。"""
        if datasource_key != DEFAULT_DATASOURCE_KEY and not await self._ports.ds_checker.is_usable(
            datasource_key, tenant_id
        ):
            raise InvalidDatasource(datasource_key)

    async def _open_turn(self, *, trace_id: str, session_id: str, user_id: str) -> tuple[str, bool]:
        """建在途轮:trace 冲突换服务端新值重试(入站头可重名);失败降级不建行。"""
        store = self._ports.turn_store
        if store is None:
            return trace_id, False
        for _ in range(3):
            if await store.insert_turn(trace_id=trace_id, session_id=session_id, user_id=user_id):
                return trace_id, True
            trace_id = new_trace_id()
            set_trace_id(trace_id)  # 用量/审计/响应头与本轮同值
            log.warning("聊天轮 trace 冲突,改用服务端生成值 session=%s", session_id)
        log.error("聊天轮 trace 连续冲突,本轮不建状态行 session=%s", session_id)
        return trace_id, False

    async def _record_user_turn(
        self, turn: _TurnContext, *, streaming: bool = False
    ) -> PreparedQuery:
        """补全 history/兜底分类/附件,落 USER 消息并生成本轮 trace_id。"""
        # history:显式优先;否则按会话从消息表补全(最近 5 条)+ 前情摘要
        history_summary = ""
        if turn.history:
            effective_history = turn.history
        else:
            effective_history = (
                await self._ports.repo.recent_user_questions(turn.sid, limit=HISTORY_FILL_LIMIT)
                if turn.sid is not None
                else []
            )
            if turn.sid is not None and turn.persist and self._ports.summary_store is not None:
                history_summary = await self._ports.summary_store.get_summary(turn.sid)
                if history_summary:
                    log.info("会话摘要注入 session=%s chars=%d", turn.sid, len(history_summary))
        # 上一轮兜底分类(澄清防循环判据;仅落库会话携带,诊断字段不入响应)
        last_fallback = (
            (await self._ports.repo.last_fallback_type(turn.sid) or "")
            if turn.sid is not None
            else ""
        )
        last_clarification = ""
        if last_fallback == "CLARIFY" and turn.sid is not None:
            try:
                recent = await self._ports.repo.list_messages(session_id=turn.sid, limit=2)
                for row in reversed(recent):
                    if row.get("role") == "ASSISTANT":
                        last_clarification = str(row.get("summary") or "").strip()
                        break
            except Exception:  # 澄清上下文缺失只降级为普通多轮,不阻断本轮
                log.warning("上一轮澄清问句读取失败 session=%s", turn.sid, exc_info=True)
                # 读语句失败会中止事务;不 rollback 会让本轮后续写 USER 行失败
                await self._ports.repo.rollback()
        attachments = await self._validate_attachments(
            turn.attachment_ids, user_id=turn.user_id, tenant_id=turn.tenant_id
        )
        trace_id = ensure_trace_id()  # 与响应头 X-Trace-Id / 用量落库同一值
        turn_open = False
        user_message_id: str | None = None
        if turn.sid is not None:
            user_message_id = await self._ports.repo.insert_message(
                session_id=turn.sid,
                role="USER",
                question=turn.question,
                status="SUCCESS",
                attachments=attachments,
            )
            if streaming and self._ports.turn_store is not None:
                trace_id, turn_open = await self._open_turn(
                    trace_id=trace_id, session_id=turn.sid, user_id=turn.user_id
                )
            await self._ports.repo.commit()
        return PreparedQuery(
            tenant_id=turn.tenant_id,
            resolved_key=turn.resolved_key,
            sid=turn.sid,
            effective_history=effective_history,
            trace_id=trace_id,
            history_summary=history_summary,
            user_id=turn.user_id,
            attachments=attachments,
            last_fallback=last_fallback,
            last_clarification=last_clarification,
            user_message_id=user_message_id,
            turn_open=turn_open,
        )

    async def _resolve_session(
        self,
        *,
        user_id: str,
        tenant_id: str,
        question: str,
        session_id: str | None,
        persist: bool,
        datasource_key: str,
    ) -> str | None:
        """会话:显式传入校验归属(不命中 404 同形);缺省且 persist 时新建。"""
        if session_id is not None:
            sid = await self._ports.repo.find_session_owned(
                session_id=session_id, user_id=user_id, tenant_id=tenant_id
            )
            if sid is None:
                raise SessionNotFound(session_id)
            return sid
        if not persist:
            return None
        return await self._ports.repo.create_session(
            user_id=user_id,
            tenant_id=tenant_id,
            title=question[:SESSION_TITLE_LEN],
            datasource_key=datasource_key,
        )

    async def _validate_attachments(
        self,
        attachment_ids: list[str] | None,
        *,
        user_id: str,
        tenant_id: str,
    ) -> list[dict[str, object]] | None:
        """附件归属校验(当前用户+租户+未消费;任一无效 404 同形,
        不进 agent 回调);checker 未接线(部署缺陷)且引用非空=fail-closed。"""
        if not attachment_ids:
            return None
        if self._ports.attachment_checker is None:
            log.error("AttachmentChecker 未注入但请求携带附件")
            raise AttachmentNotFound(",".join(attachment_ids))
        attachments = await self._ports.attachment_checker.validate_owned(
            ids=attachment_ids, user_id=user_id, tenant_id=tenant_id
        )
        if attachments is None:
            raise AttachmentNotFound(",".join(attachment_ids))
        return attachments

    async def _react_tools(
        self, user_id: str, agent_mode: str, tenant_id: str
    ) -> list[dict[str, object]] | None:
        """React 模式下按用户授权返回工具；recipe 模式或未配置时返回 None。"""
        if agent_mode != "react" or self._ports.tool_specs is None:
            return None
        return await self._ports.tool_specs.authorized_tools(user_id, tenant_id)

    async def _memory_short_circuit(
        self,
        p: PreparedQuery,
        *,
        question: str,
        persist: bool,
        datasource_key: str,
    ) -> ChatOutcome | None:
        """识别并处理“记住……”请求；非记忆请求或未配置记忆服务时返回 None，继续问答。"""
        if self._ports.memory is None:
            return None
        content = await self._ports.memory.explicit_intent(question)
        if content is None:
            return None
        saved = await self._ports.memory.form_explicit(
            user_id=p.user_id, tenant_id=p.tenant_id, content=content
        )
        if saved:
            reply = AgentReply(success=True, verdict="PASS", summary=f"已记住:{content}")
        else:
            reply = AgentReply(success=False, verdict="BLOCKED", error="MEMORY_SENSITIVE")
        outcome = await self._finalize_reply(
            reply=reply,
            sid=p.sid,
            tenant_id=p.tenant_id,
            datasource_key=datasource_key,
            question=question,
            persist=persist,
            repo=self._ports.repo,
            history_writer=None,
            trace_id=p.trace_id,
            attachments=p.attachments,
            user_id=p.user_id,
        )
        return dataclasses.replace(outcome, memory_shortcut=True)

    async def _recall_memory_hint(
        self, *, user_id: str, tenant_id: str, question: str
    ) -> tuple[str, int | None]:
        """调用 Agent 前读取记忆与偏好提示,并捕获偏好人工版本;
        读取失败时不注入,版本缺失时跳过自动写入。"""
        if self._ports.memory is None:
            return "", None
        parts: list[str] = []
        try:
            mem = await self._ports.memory.recall_hint(
                user_id=user_id, tenant_id=tenant_id, question=question
            )
            if mem:
                parts.append(mem)
        except Exception:  # 记忆读取失败不影响问答
            log.warning("记忆召回异常(降级无注入)", exc_info=True)
        try:
            pref = await self._ports.memory.preference_hint(user_id=user_id, tenant_id=tenant_id)
            if pref:
                parts.append(pref)
        except Exception:  # 偏好读取失败不影响问答
            log.warning("偏好注入异常(降级无注入)", exc_info=True)
        revision: int | None = None
        try:
            revision = await self._ports.memory.current_revision(
                user_id=user_id, tenant_id=tenant_id
            )
        except Exception:  # 版本捕获失败只放弃自动写入
            log.warning("偏好人工版本捕获异常(本轮自动写入跳过)", exc_info=True)
        return "\n\n".join(parts), revision

    async def _guard_input(
        self,
        *,
        user_id: str,
        tenant_id: str,
        trace_id: str,
        question: str,
        history: list[str],
    ) -> tuple[bool, str, list[str]]:
        """检查问句和历史记录，返回拦截状态及处理后的文本；未配置时原样放行。"""
        if self._ports.guardrail is None:
            return False, question, history
        blocked, processed = await self._ports.guardrail.check_input(
            trace_id=trace_id,
            user_id=user_id,
            tenant_id=tenant_id,
            texts=[question, *history],
        )
        return blocked, processed[0], processed[1:]

    async def _guard_blocked_outcome(
        self,
        p: PreparedQuery,
        *,
        question: str,
        persist: bool,
        datasource_key: str,
    ) -> ChatOutcome:
        """输入护栏拦截的统一终态:REJECTED 落库(persist 时)+ 安全检查文案,
        不回调 Agent 面(spec「输入护栏」)。"""
        return await self._finalize_reply(
            reply=AgentReply(success=False, verdict="BLOCKED", error="GUARDRAIL_INPUT"),
            sid=p.sid,
            tenant_id=p.tenant_id,
            datasource_key=datasource_key,
            question=question,
            persist=persist,
            repo=self._ports.repo,
            history_writer=None,
            trace_id=p.trace_id,
            attachments=p.attachments,
            user_id=p.user_id,
        )

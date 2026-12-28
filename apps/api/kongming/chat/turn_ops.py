"""轮操作用例:取消在途轮、SQL 再执行、执行计划解释、重看打开。

与问答编排(query/start_stream)并列的变化轴;归属定位与数据源预检
复用 query_prep 的前段件。
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from kongming.chat import replay_open
from kongming.chat.agent_client import AgentReply
from kongming.chat.domain_errors import ExplainNoSql, MessageNotFound, blocked_friendly
from kongming.chat.inflight import TurnCanceller, TurnSettlement
from kongming.chat.replay_open import ReplayHandle
from kongming.chat.results import ChatOutcome, ExplainView
from kongming.chat.tenant_resolve import resolve_tenant
from kongming.trace import ensure_trace_id

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from kongming.chat.agent_client import AgentReply
    from kongming.chat.ports import ChatRepo as _ChatRepo
    from kongming.chat.results import ChatOutcome as _ChatOutcome
    from kongming.chat.service import ServicePorts
    from kongming.rag.ports import QueryHistoryWriter as _QueryHistoryWriter

log = logging.getLogger(__name__)


class TurnOpsMixin:
    """轮操作用例(组合进 ChatService)。

    宿主面以 TYPE_CHECKING 声明承载类型检查,运行时由 ChatService 提供。"""

    if TYPE_CHECKING:
        _ports: ServicePorts

        def _require_ds_usable(self, datasource_key: str, tenant_id: str) -> Awaitable[None]: ...

        def _finalize_unavailable(
            self,
            *,
            sid: str | None,
            repo: _ChatRepo,
            datasource_key: str = "",
            attachments: list[dict[str, object]] | None = None,
            stage_trace: list[dict[str, object]] | None = None,
        ) -> Awaitable[_ChatOutcome]: ...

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

    async def cancel_turn(self, *, user_id: str, trace_id: str) -> TurnSettlement:
        """取消一轮在途流式问答,或回答该轮已如何结束;
        不在途且本人名下无落库结果时抛 TurnNotFound。

        三步:本实例登记命中→本地编排(快路径,不依赖跨实例登记);未命中且接有
        跨实例协作→凭共享登记转给持有该轮的实例;仍无结果→按落库结果回答。"""
        canceller = TurnCanceller(
            agent=self._ports.agent, turns=self._ports.turns, repo=self._ports.repo
        )
        turns = self._ports.turns
        if turns is None or not turns.find_all(user_id=user_id, trace_id=trace_id):
            federation = self._ports.federation
            if federation is not None:
                settled = await federation.cancel_remote(trace_id=trace_id, user_id=user_id)
                if settled is not None:
                    return settled
        return await canceller.cancel(user_id=user_id, trace_id=trace_id)

    async def _locate_executable_target(
        self, *, user_id: str, tenant_key: str | None, message_id: str
    ) -> tuple[str, str, dict[str, object]]:
        """rerun/explain 共用前奏:租户解析→落库目标定位(归属校验)→数据源
        预检;返回 (tenant_id, resolved_key, target),无目标即 MessageNotFound。"""
        tenant_id, resolved_key = await resolve_tenant(self._ports.repo, user_id, tenant_key)
        target = await self._ports.repo.find_explain_target(
            message_id=message_id, user_id=user_id, tenant_id=tenant_id
        )
        if target is None:
            raise MessageNotFound(message_id)
        ds_key = str(target["datasource_key"])
        await self._require_ds_usable(ds_key, tenant_id)
        return tenant_id, resolved_key, target

    async def rerun_artifact(
        self, *, user_id: str, tenant_key: str | None, message_id: str, sql: str
    ) -> ChatOutcome:
        """SQL 卡再执行:归属校验(会话快照数据源)+ 六层防御(复用
        internal 执行)+ 结果落新 assistant 消息(不覆盖原 artifact);
        输出经护栏(_finalize_reply 同源)。"""
        tenant_id, resolved_key, target = await self._locate_executable_target(
            user_id=user_id, tenant_key=tenant_key, message_id=message_id
        )
        ds_key = str(target["datasource_key"])
        # ExecuteRunner 端口由组合根绑定 internal.service.execute(与 EXPLAIN 同范式);
        # rerun 全程不用 explainer,不做无谓检查
        if self._ports.runner is None:  # 组合根未接线(部署缺陷)——友好降级
            log.error("ExecuteRunner 未注入,再执行不可用")
            return await self._finalize_unavailable(
                sid=None, repo=self._ports.repo, datasource_key=ds_key
            )
        trace_id = ensure_trace_id()  # 执行与输出护栏审计同一 trace
        result = await self._ports.runner.run(
            trace_id=trace_id,
            tenant_key=resolved_key,
            datasource_key=ds_key,
            sql_text=sql,
            user_id=user_id,
        )
        reply = AgentReply(
            success=result.verdict == "PASS",
            verdict=result.verdict,
            summary="",  # 再执行无 LLM 摘要;摘要留空(结果集即产物)
            columns=result.columns,
            rows=result.rows,
            sql=sql,
            error=result.reason,
        )
        # spec「写操作拦截:不执行,不落新结果消息」——非 PASS(BLOCKED/ERROR)
        # 不落新 assistant 消息(否则 REJECTED 的 sql_text 会再生成可执行的
        # sql 卡);错误经响应返回
        persist_sid = str(target["session_id"]) if result.verdict == "PASS" else None
        return await self._finalize_reply(
            reply=reply,
            sid=persist_sid,
            tenant_id=tenant_id,
            datasource_key=ds_key,
            question="",  # history_writer=None 时无消费方(再执行不回写 query_history)
            persist=True,
            repo=self._ports.repo,
            history_writer=None,  # 编辑后 SQL 不回写 query_history(防污染 few-shot)
            trace_id=trace_id,
            user_id=user_id,
        )

    async def explain_message(
        self, *, user_id: str, tenant_key: str | None, message_id: str
    ) -> ExplainView:
        """message_id 引用形态:客户端不可提交裸 SQL;被分析 SQL 恒为落库消息
        的 agent 产出,数据源取会话落库快照(非切换器实时值);完整防线在
        ExplainRunner 实现侧(与 /internal/sql/execute 同源私有段)。"""
        tenant_id, resolved_key, target = await self._locate_executable_target(
            user_id=user_id, tenant_key=tenant_key, message_id=message_id
        )
        sql_raw = target.get("sql_text")
        sql_text = str(sql_raw) if sql_raw is not None else ""
        if not sql_text.strip():
            raise ExplainNoSql(message_id)
        ds_key = str(target["datasource_key"])
        await self._require_ds_usable(ds_key, tenant_id)
        if self._ports.explainer is None:  # 组合根未接线(部署缺陷)——友好降级不裸 500
            log.error("ExplainRunner 未注入,执行计划不可用")
            return ExplainView(success=False, error="执行计划暂不可用,请稍后重试")
        outcome = await self._ports.explainer.explain(
            trace_id=uuid.uuid4().hex,
            tenant_key=resolved_key,
            datasource_key=ds_key,
            sql_text=sql_text,
            user_id=user_id,
        )
        if outcome.verdict == "PASS":
            return ExplainView(success=True, plan=outcome.plan)
        if outcome.verdict == "BLOCKED":
            return ExplainView(success=False, error=blocked_friendly(outcome.reason))
        return ExplainView(
            success=False,
            error=(
                f"执行计划失败:{outcome.reason}" if outcome.reason else "执行计划失败,请稍后重试"
            ),
        )

    async def open_replay(
        self,
        *,
        user_id: str,
        tenant_key: str | None,
        session_id: str,
        after: str | None = None,
    ) -> ReplayHandle:
        """打开会话当前轮的重看(用例在 replay_open;此处只做端口转接)。"""
        return await replay_open.open_replay(
            repo=self._ports.repo,
            turns=self._ports.turn_store,
            replay=self._ports.replay,
            user_id=user_id,
            tenant_key=tenant_key,
            session_id=session_id,
            after=after,
        )

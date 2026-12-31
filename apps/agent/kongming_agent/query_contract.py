"""问答契约单源:请求/响应模型与终态映射(从 main.py 按职责拆出,F1)。

本模块只承载「进图前的状态装配」与「图终态 → QueryOut 的收口映射」,
不含 FastAPI 端点;main.py 的端点薄壳从这里 import 同名符号以维持既有
import 面(测试与 api 侧按 kongming_agent.main 引用,行为零变化)。
"""

import json
from collections.abc import AsyncIterator
from typing import Annotated, cast

# 本模块符号由 main.py/react_resume.py 跨模块复用;函数为消费入口而非死代码。
# pyright: reportUnusedFunction=false, reportPrivateUsage=false
from pydantic import BaseModel, Field

from kongming_agent.diagnostics import diagnostics, flow_verdict
from kongming_agent.graph.clarify_options import (
    MAX_CLARIFY_OPTION_LENGTH,
    MAX_CLARIFY_OPTIONS,
    sanitize_clarify_options,
)
from kongming_agent.graph.react.state import ReactState
from kongming_agent.graph.state import (
    DEFAULT_DATASOURCE_KEY,
    VERDICT_PASS,
    AgentState,
    ExecutionResult,
)
from kongming_agent.prompt_fingerprint import prompt_fingerprint
from kongming_agent.streaming import sse_frame as _sse_frame

# prompt 资产指纹(启动期一次计算,纯函数同源;任一字变化即换指纹,
# 跨重启稳定)——随每轮 QueryOut 携带,api 侧落 chat_message.prompt_version
_PROMPT_VERSION = prompt_fingerprint()


class QueryIn(BaseModel):
    """控制面 → agent 的问答请求(nl2sql spec「控制面回调 Agent 面」)。"""

    trace_id: str = Field(min_length=1, max_length=64)  # 与审计同宽,全程贯穿
    tenant_key: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1)
    user_id: str | None = None  # 缺省=系统调用(控制面豁免语义见 sql-execution spec)
    history: list[str] = []  # user 问句列表,旧→新
    datasource_key: str = DEFAULT_DATASOURCE_KEY
    # 控制面注入的用户记忆提示；为空时不注入。
    memory_hint: str = ""
    # 更早轮次概要(控制面后端补全时注入;显式 history 轮次为空)
    history_summary: str = Field(default="", max_length=4000)
    # 图片附件引用(一次性消费;空=纯文本)
    attachment_ids: list[str] = []
    # 上一轮兜底分类(澄清防循环判据;诊断字段,缺省不携带)
    last_fallback: str | None = None
    # 上一轮澄清问句(与用户补充回答一起补全,缺省不携带)
    last_clarification: str = ""


class QueryOut(BaseModel):
    success: bool
    verdict: str | None = None  # PASS / BLOCKED / ERROR / NO_DATA(如实说明)
    # None=未生成 SQL(LLM 故障——起 no_data 短路判别为 NO_DATA,不再落 None)
    summary: str = ""
    insights: list[dict[str, str]] = []
    stats: dict[str, object] = {}
    columns: list[str] = []
    rows: list[list[object]] = []
    sql: str = ""
    retry_count: int = 0
    error: str | None = None
    # 管理面诊断信息由 API 落库；单轮问答未改写时为空。
    resolved_question: str | None = None
    # prompt 资产指纹(启动期计算;纯函数同源,前 8 位)
    prompt_version: str | None = None
    # 语义层口径命中(空=无命中;api 侧随 result_json 落库+回显)
    metric_hits: list[dict[str, str | None]] = []
    # 文档道结构化来源(空=SQL 道/无命中;落库+回显)
    sources: list[dict[str, str]] = []
    related_references: list[dict[str, str]] = []
    # 兜底轮分类(CHITCHAT/CLARIFY;管理面诊断,api 落库不进用户响应)
    fallback_type: str | None = None
    clarify_options: list[Annotated[str, Field(max_length=MAX_CLARIFY_OPTION_LENGTH)]] = Field(
        default_factory=list[str], max_length=MAX_CLARIFY_OPTIONS
    )
    # 仅挂载用量收集器的 /query_react 请求会返回明细。
    usage_records: list[dict[str, object]] = []


class QueryReactIn(QueryIn):
    """ReAct 端点请求:QueryIn 字段 + api 注入的授权工具 schema(唯一真理源=api)。

    tools 为空列表时 LLM 无工具可用,退化为纯文本问答(成功终态,不报错)。
    """

    tools: list[dict[str, object]] = []
    # Bot 系统提示(身份/场景段;内核纪律后缀由 prompts 强制拼接)
    bot_system_prompt: str = ""
    # Bot 模型覆盖(注册表名;空=任务路由/主模型)
    model: str = ""
    # 渠道标记(审计平铺给 tool/execute)
    channel: str = "chat"
    # 仅 Bot 请求启用同步采集；普通 chat 和 workflow 保持异步上报。
    collect_usage: bool = False
    # 任务通道续读绑定(worker task_context 取自身任务上下文)
    task_id: str = ""


def _initial_state(req: QueryIn) -> AgentState:
    """把问答请求装配成 8 节点图的初始状态(附件旗标驱动问答分流)。"""
    state: AgentState = {
        "trace_id": req.trace_id,
        "tenant_key": req.tenant_key,
        "question": req.question,
        "user_id": req.user_id,
        "history": req.history,
        "datasource_key": req.datasource_key,
        "retry_count": 0,
        "memory_hint": req.memory_hint,
        "history_summary": req.history_summary,
        "has_attachments": bool(req.attachment_ids),  # 图片附件会影响问答分流。
    }
    if req.last_fallback:
        state["last_fallback"] = req.last_fallback  # 澄清防循环判据(缺省不带)
    if req.last_clarification:
        state["last_clarification"] = req.last_clarification
    return state


def _initial_react_state(req: QueryReactIn) -> ReactState:
    """把 ReAct 请求装配成 ReAct 图初始状态(tools/bot 提示/渠道随状态下发)。"""
    return {
        "trace_id": req.trace_id,
        "tenant_key": req.tenant_key,
        "task_id": req.task_id,
        "question": req.question,
        "user_id": req.user_id,
        "history": req.history,
        "datasource_key": req.datasource_key,
        "tools": req.tools,
        "rounds": 0,
        "memory_hint": req.memory_hint,
        "history_summary": req.history_summary,
        "bot_system_prompt": req.bot_system_prompt,
        "model_override": req.model,
        "channel": req.channel,
    }


def _build_query_out(final: dict[str, object]) -> QueryOut:
    """终态构造(同步/流式共用,单一定义防字段漂移;nl2sql-agent spec)。"""
    if final.get("llm_unavailable"):
        return QueryOut(success=False, error="LLM 服务暂不可用,请稍后重试")
    if final.get("prompt_budget_exceeded"):
        # 如实归因——不可切段(纪律/问句/自愈喂回)本身已超模型窗口,
        # 自动收敛救不回来的配置型失败
        return QueryOut(
            success=False,
            verdict="ERROR",
            error=(
                "本轮问题的上下文已超出模型可处理范围(自动收敛后仍无法容纳),"
                "请缩小问题范围,或联系管理员调整模型上下文窗口配置"
            ),
        )
    execution = final.get("execution")
    verdict = flow_verdict(final)
    summary = final.get("summary", "")
    insights = final.get("insights", [])
    stats = final.get("stats", {})
    sql = final.get("generated_sql", "")
    retry = final.get("retry_count", 0)
    error = final.get("error")
    diag = diagnostics(final)
    # error 非空 ⇒ 恒非成功终态(轮次触顶携带部分结果的形态:execution
    # 可能 PASS 但 error 优先;其余既有形态 error 与非 PASS 并存,零影响)
    has_error = isinstance(error, str) and bool(error)
    return QueryOut(
        success=(
            isinstance(execution, ExecutionResult)
            and execution.verdict == VERDICT_PASS
            and not has_error
        ),
        verdict=verdict,
        resolved_question=diag.resolved,
        prompt_version=_PROMPT_VERSION,
        metric_hits=diag.metric_hits,
        sources=diag.sources,
        related_references=diag.related_references,
        fallback_type=diag.fallback,
        clarify_options=(
            sanitize_clarify_options(final.get("clarify_options"))
            if diag.fallback == "CLARIFY"
            else []
        ),
        summary=summary if isinstance(summary, str) else "",
        # isinstance 守卫后 cast 收窄(守卫产物元素/键型仍 Unknown;cast 运行时恒等)
        insights=cast("list[dict[str, str]]", insights) if isinstance(insights, list) else [],
        stats=cast("dict[str, object]", stats) if isinstance(stats, dict) else {},
        columns=execution.columns if isinstance(execution, ExecutionResult) else [],
        rows=execution.rows if isinstance(execution, ExecutionResult) else [],
        sql=sql if isinstance(sql, str) else "",
        retry_count=retry if isinstance(retry, int) else 0,
        error=str(error) if isinstance(error, str) and error else None,
    )


async def _single_result_frames(out: QueryOut) -> AsyncIterator[str]:
    """单帧 result 终态(预处理失败等早退形态)。"""
    yield _sse_frame("result", out.model_dump_json())


def _internal_error_frame() -> str:
    """意外异常的 error 终态帧(8 节点图与 ReAct 图流式共用,文案单源)。"""
    return json.dumps(
        {"error": "问答服务内部错误,请稍后重试", "reason_code": None},
        ensure_ascii=False,
    )

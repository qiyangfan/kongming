"""Agent 内网服务入口(ADR-002):NL2SQL、ReAct、向量化、表元数据润色与
报告生成端点;所有端点由内部令牌保护。"""

import hmac
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import nullcontext
from typing import cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse, Response

from kongming_agent import deps
from kongming_agent.collab_wiring import make_collab_runner
from kongming_agent.describer import (
    ColumnSpec,
    DescribeError,
    TableSpec,
    describe_table,
)
from kongming_agent.graph.budget import PromptBudgetExceeded
from kongming_agent.graph.build import get_graph
from kongming_agent.graph.react import get_react_graph, react_recursion_limit
from kongming_agent.graph.state import (
    DEFAULT_DATASOURCE_KEY,
    DEFAULT_TENANT_KEY,
    AgentState,
)
from kongming_agent.inflight import abort_inflight, in_owned_task
from kongming_agent.internal_callback import llm_callback as _llm_callback
from kongming_agent.llm import LlmError
from kongming_agent.llm_usage import collect_usage
from kongming_agent.logging_setup import setup_logging
from kongming_agent.memory_api import router as memory_router
from kongming_agent.prompt_fingerprint import prompt_fingerprint

# F1 拆分:问答契约与检查点恢复协议各自成模块;此处 re-export 维持
# 既有 import 面(测试与控制面依赖 main 的这些名字)。
# 端点薄壳:契约符号来自 query_contract/react_resume(跨模块复用私有名,既有 import 面)。
# pyright: reportPrivateUsage=false
from kongming_agent.query_contract import (
    QueryIn,
    QueryOut,
    QueryReactIn,
    _build_query_out,
    _initial_react_state,
    _initial_state,
    _internal_error_frame,
    _single_result_frames,
)
from kongming_agent.react_resume import _run_react, _run_react_task
from kongming_agent.report_gen import run_report_generation
from kongming_agent.session_summary_api import router as session_summary_router
from kongming_agent.settings import Settings
from kongming_agent.streaming import consume_chunk as _consume_chunk
from kongming_agent.streaming import sse_frame as _sse_frame
from kongming_agent.task_gen import run_task as run_task_orchestration
from kongming_agent.vision_page_api import router as vision_page_router

log = logging.getLogger(__name__)

_settings = Settings()
_settings.fail_closed_checks()

# SQL 安全引擎启动自检(validate 预检解析底座;失败告警降级 builtin,不阻断)
from kongming_agent import sqlguard  # noqa: E402

sqlguard.startup_self_check(_settings.sqlguard_mode)

setup_logging(level=_settings.log_level, json_logs=False)

app = FastAPI(
    title="Kongming Agent",
    version="0.1.0",
    description="Agent 面:零凭证、纯脑力。不直面用户流量。",
)
app.include_router(session_summary_router)
app.include_router(vision_page_router)
app.include_router(memory_router)


@app.middleware("http")
async def require_internal_token(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    if request.url.path == "/healthz":  # 存活探针豁免
        return await call_next(request)
    token = request.headers.get("X-Internal-Token", "")
    if not _settings.internal_token or not hmac.compare_digest(token, _settings.internal_token):
        # middleware 中抛 HTTPException 会变 500,必须返回响应
        return JSONResponse(status_code=403, content={"detail": "internal channel closed"})
    return await call_next(request)


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    return {"status": "ok", "app": _settings.app_name}


class EmbeddingIn(BaseModel):
    """批量向量化请求(api 回调,问句/知识文本 → 向量)。"""

    texts: list[str] = Field(min_length=1)


class EmbeddingOut(BaseModel):
    vectors: list[list[float]]


@app.post("/internal/embedding", response_model=EmbeddingOut, tags=["internal"])
async def embedding(req: EmbeddingIn) -> EmbeddingOut:
    """批量向量化:embedding key 仅 agent 面持有(ADR-002);上限由 llm 客户端校验。"""
    if len(req.texts) > _settings.embedding_max_texts:
        raise HTTPException(status_code=422, detail="texts 超单批上限")
    try:
        vectors = await deps.get_llm().embed(req.texts)
    except LlmError as e:
        # LLM 层失败收敛 503:api 侧按「embedding 不可用」降级(纯全文路/回写跳过)
        raise HTTPException(status_code=503, detail=f"embedding unavailable: {e}") from e
    return EmbeddingOut(vectors=vectors)


class DescribeColumnIn(BaseModel):
    name: str
    type: str = ""
    comment: str = ""


class DescribeTableIn(BaseModel):
    """表结构润色请求(api 回调——内省产物,非业务行数据)。"""

    table_name: str
    schema_name: str
    table_comment: str = ""
    columns: list[DescribeColumnIn] = Field(min_length=1)


class DescribeTableOut(BaseModel):
    enriched: bool  # False 时 API 使用原始表结构。
    table_comment: str = ""
    columns_comment: dict[str, str] = {}
    sample_queries: list[str] = []
    alias: str = ""  # 业务称谓别名(enriched=True 时有效)


@app.post("/internal/describe-table", response_model=DescribeTableOut, tags=["internal"])
async def describe_table_endpoint(req: DescribeTableIn) -> DescribeTableOut:
    """LLM 润色表元数据;失败不抛 5xx(enriched=False),由 api 侧降级不阻断整批。"""
    spec = TableSpec(
        table_name=req.table_name,
        schema_name=req.schema_name,
        table_comment=req.table_comment,
        columns=[ColumnSpec(name=c.name, type=c.type, comment=c.comment) for c in req.columns],
    )
    try:
        described = await describe_table(spec, deps.get_llm())
    except DescribeError:
        return DescribeTableOut(enriched=False)
    return DescribeTableOut(
        enriched=True,
        table_comment=described.table_comment,
        columns_comment=described.columns_comment,
        sample_queries=described.sample_queries,
        alias=described.alias,
    )


class TitleIn(BaseModel):
    """会话标题改写请求(api 回调,首轮成功后异步触发)。"""

    question: str = Field(min_length=1, max_length=2000)


class TitleOut(BaseModel):
    rewritten: bool  # False 时 API 保留截断标题。
    title: str = ""


@app.post("/internal/rewrite-title", response_model=TitleOut, tags=["internal"])
async def rewrite_title_endpoint(req: TitleIn) -> TitleOut:
    """LLM 会话标题改写;失败不抛 5xx(rewritten=False),api 侧保持截断标题。"""
    from kongming_agent.titler import rewrite_title

    async def call() -> str:
        return await rewrite_title(req.question, deps.get_llm())

    def on_error() -> TitleOut:
        return TitleOut(rewritten=False)

    def on_ok(title: str) -> TitleOut:
        return TitleOut(rewritten=True, title=title)

    return await _llm_callback(call, on_error, on_ok)


class ScoreAnswerIn(BaseModel):
    """答案评审请求(api 评分后台任务回调,材料=问句+回答+证据装配)。"""

    material: str = Field(min_length=1, max_length=24_000)
    trace_id: str = Field(default="", max_length=64)  # 用量归因到本轮
    tenant_key: str = Field(default="", max_length=64)  # 用量租户维度


class ScoreAnswerOut(BaseModel):
    decomposed: bool  # False 时 API 不落评分(降级)。
    decomposition: dict[str, object] = {}
    score_model: str = ""  # 实际生效的评审模型名(审计归因)


@app.post("/internal/score-answer", response_model=ScoreAnswerOut, tags=["internal"])
async def score_answer_endpoint(req: ScoreAnswerIn) -> ScoreAnswerOut:
    """LLM 答案评审(只产出主张分解,分数由控制面重算);
    失败不抛 5xx(decomposed=False),api 侧不落评分仅记日志。"""
    from kongming_agent.scorer import score_answer

    async def call() -> dict[str, object]:
        return await score_answer(
            req.material,
            deps.get_llm(),
            trace_id=req.trace_id or None,
            tenant_key=req.tenant_key or None,
        )

    def on_error() -> ScoreAnswerOut:
        return ScoreAnswerOut(decomposed=False)

    def on_ok(decomposition: dict[str, object]) -> ScoreAnswerOut:
        return ScoreAnswerOut(
            decomposed=True,
            decomposition=decomposition,
            score_model=deps.get_llm().routed_model("ANSWER_SCORING"),
        )

    return await _llm_callback(call, on_error, on_ok)


class JudgeStagnationIn(BaseModel):
    """任务停滞判读请求(api 看门狗巡检回调,单次判读)。"""

    goal: str = Field(min_length=1, max_length=4_000)
    events: list[dict[str, object]] = Field(default=[], max_length=8)
    stale_sec: int = Field(ge=1)


class JudgeStagnationOut(BaseModel):
    judged: bool  # False=判读不可用,api 侧落标记事件走机械兜底。
    verdict: str = ""  # stagnant | progressing
    reason: str = ""


@app.post("/internal/judge-stagnation", response_model=JudgeStagnationOut, tags=["internal"])
async def judge_stagnation_endpoint(req: JudgeStagnationIn) -> JudgeStagnationOut:
    """任务停滞判读(看门狗 judge 侧);失败不抛 5xx(judged=False),api 侧降级。"""
    from kongming_agent.watchdog import judge_stagnation

    async def call() -> dict[str, object]:
        return await judge_stagnation(
            goal=req.goal,
            events_tail=req.events,
            stale_sec=req.stale_sec,
            llm=deps.get_llm(),
        )

    def on_error() -> JudgeStagnationOut:
        return JudgeStagnationOut(judged=False)

    def on_ok(out: dict[str, object]) -> JudgeStagnationOut:
        return JudgeStagnationOut(
            judged=True, verdict=str(out["verdict"]), reason=str(out["reason"])
        )

    return await _llm_callback(call, on_error, on_ok)


class JudgeEventIn(BaseModel):
    """事件立项判读请求(api 触发器过滤闸回调,单次判读)。"""

    source: str = Field(min_length=1, max_length=32)
    summary: str = Field(min_length=1, max_length=2_000)
    goal_preview: str = Field(default="", max_length=400)


class JudgeEventOut(BaseModel):
    judged: bool  # False=判读不可用,api 侧按不可用口径 SKIPPED。
    verdict: str = ""  # create | skip
    reason: str = ""


@app.post("/internal/judge-event", response_model=JudgeEventOut, tags=["internal"])
async def judge_event_endpoint(req: JudgeEventIn) -> JudgeEventOut:
    """事件立项判读(触发器过滤闸语义层);失败不抛 5xx(judged=False),api 侧降级。"""
    from kongming_agent.event_judge import judge_event

    async def call() -> dict[str, object]:
        return await judge_event(
            source=req.source,
            summary=req.summary,
            goal_preview=req.goal_preview,
            llm=deps.get_llm(),
        )

    def on_error() -> JudgeEventOut:
        return JudgeEventOut(judged=False)

    def on_ok(out: dict[str, object]) -> JudgeEventOut:
        return JudgeEventOut(judged=True, verdict=str(out["verdict"]), reason=str(out["reason"]))

    return await _llm_callback(call, on_error, on_ok)


class SuggestQuestionsIn(BaseModel):
    """建议问题生成请求(api 回调——结构摘要,非业务行数据)。"""

    digest: str = Field(min_length=1, max_length=20_000)


class SuggestQuestionsOut(BaseModel):
    questions: list[str] = []
    generated: bool  # False 时 API 返回空清单且不缓存。


@app.post("/internal/suggest-questions", response_model=SuggestQuestionsOut, tags=["internal"])
async def suggest_questions_endpoint(req: SuggestQuestionsIn) -> SuggestQuestionsOut:
    """LLM 建议问题生成;失败不抛 5xx(generated=False),api 侧降级。"""
    from kongming_agent.suggester import suggest_questions

    async def call() -> list[str]:
        return await suggest_questions(req.digest, deps.get_llm())

    def on_error() -> SuggestQuestionsOut:
        return SuggestQuestionsOut(generated=False)

    def on_ok(questions: list[str]) -> SuggestQuestionsOut:
        return SuggestQuestionsOut(generated=True, questions=questions)

    return await _llm_callback(call, on_error, on_ok)


@app.get("/internal/models", tags=["internal"])
async def list_models() -> dict[str, list[str]]:
    """注册表模型名(Bot model 校验用;agent 唯一真理源)。"""
    return {"models": sorted(Settings().parse_registry().keys())}


class PromptFingerprintOut(BaseModel):
    """prompt 资产内容指纹(评估跨版本可比性判定)。"""

    prompt_fingerprint: str


@app.get("/internal/prompt-fingerprint", response_model=PromptFingerprintOut, tags=["internal"])
async def prompt_fingerprint_endpoint() -> PromptFingerprintOut:
    """prompt 资产全集内容指纹(控制面/评估器可取;共用同一纯函数)。

    受既有 X-Internal-Token 中间件守门(ADR-002 不变);纯函数直算,零状态。
    """
    return PromptFingerprintOut(prompt_fingerprint=prompt_fingerprint())


class GenerateReportIn(BaseModel):
    """报告生成编排请求(api 报告域后台任务回调,字段=编排素材)。"""

    report_id: str
    trace_id: str = ""
    tenant_key: str = DEFAULT_TENANT_KEY
    datasource_key: str = DEFAULT_DATASOURCE_KEY
    user_id: str | None = None
    instruction: str = ""
    title: str = ""
    context_digest: str = ""


class TaskRunIn(BaseModel):
    """任务编排请求(api 任务域后台派发回调)。
    epoch=派发代际(0042 双执行者闸):编排全程携带,控制面失配即拦。"""

    task_id: str
    epoch: int = 0
    trace_root: str = ""
    tenant_key: str = DEFAULT_TENANT_KEY
    datasource_key: str = DEFAULT_DATASOURCE_KEY
    user_id: str | None = None
    goal: str = ""
    budget: dict[str, object] = {}
    tools: list[dict[str, object]] = []


@app.post("/internal/task-run", tags=["internal"])
async def task_run(req: TaskRunIn) -> dict[str, object]:
    """任务编排:规划→逐步执行(单步有界 ReAct,证据驱动;
    声明协作拓扑的步骤走协作编排)→回写。agent 面零任务持久状态;
    审批/预算/暂停由控制面回调决策驱动。"""

    async def _run_step(question: str, extra: dict[str, object]) -> dict[str, object]:
        tools_raw = extra.get("tools")
        tools = cast("list[dict[str, object]]", tools_raw if isinstance(tools_raw, list) else [])
        req_inner = QueryReactIn(
            trace_id=str(req.trace_root or "task"),
            tenant_key=req.tenant_key,
            datasource_key=req.datasource_key,
            user_id=req.user_id,
            question=question,
            history=[],
            tools=tools,
            channel="task",  # 工具执行审计归因到任务编排(区别于交互问答)
        )
        # 任务步骤受限循环带线程上下文与恢复提示
        # (快照续跑/图内挂起/决策恢复;协作步骤不落此路)
        task_id = str(extra.get("task_id") or "")
        step_id = str(extra.get("step_id") or "")
        hint = extra.get("resume_confirm")
        if task_id and step_id:
            return await _run_react_task(
                req_inner,
                task_id=task_id,
                step_id=step_id,
                resume_confirm=hint if isinstance(hint, dict) else None,  # pyright: ignore[reportUnknownArgumentType]
            )
        return await _run_react(req_inner)

    # 组合根:协作步骤执行器(开账 fail-closed、worker=受限 ReAct、
    # 账本/用量/trace 归集;装配细节单源在 collab_wiring)。
    # 适配壳:collab_wiring 以 dict 载荷解耦 QueryReactIn(避免反向依赖本模块)
    async def _react_adapter(req: object) -> dict[str, object]:
        if isinstance(req, QueryReactIn):
            return await _run_react(req)
        payload = cast("dict[str, object]", req)
        return await _run_react(QueryReactIn(**payload))  # type: ignore[arg-type]

    collab_runner = make_collab_runner(
        api=deps.get_api(),
        llm=deps.get_llm(),
        settings=_settings,
        react_runner=_react_adapter,
        task_id=req.task_id,
        tenant_key=req.tenant_key,
        datasource_key=req.datasource_key,
        user_id=req.user_id,
        trace_root=str(req.trace_root or ""),
        tools=req.tools or [],
    )

    return await run_task_orchestration(
        payload=req.model_dump(),
        llm=deps.get_llm(),
        api=deps.get_api(),
        settings=_settings,
        step_runner=_run_step,
        collab_runner=collab_runner,
    )


@app.post("/internal/generate-report", tags=["internal"])
async def generate_report(req: GenerateReportIn) -> dict[str, object]:
    """报告生成编排:规划→逐叶取数(既有工具回调)→逐章撰写→组装。

    长任务:多轮 LLM+多次取数,httpx 侧由 api 以独立长超时等待;编排内部
    预算三约束(LLM 调用/token/墙钟)耗尽即停,PARTIAL 诚实收口。响应即
    编排终态载荷(sections 绑定含快照),持久化/版本化/终态落库在 api 侧。"""
    return await run_report_generation(
        payload=req.model_dump(),
        llm=deps.get_llm(),
        api=deps.get_api(),
        settings=_settings,
    )


@app.post("/query", response_model=QueryOut, tags=["agent"])
async def query(req: QueryIn) -> QueryOut:
    from kongming_agent.multimodal import AttachmentError

    try:
        req.question = await _combine_with_attachments(req)  # (空附件零改动)
    except AttachmentError as e:
        return QueryOut(success=False, verdict="ERROR", summary="", error=str(e))
    final = await _run_graph(req)
    return _build_query_out(final)


async def _combine_with_attachments(req: QueryIn) -> str:
    """图片附件预处理(进图前,图结构零改动);fail-closed 任一件失败
    即 AttachmentError;纯文本零调用。"""
    from kongming_agent.multimodal import combine_question, preprocess_attachments

    prefix = await preprocess_attachments(
        req.attachment_ids,
        tenant_key=req.tenant_key,
        user_id=req.user_id,
        api=deps.get_api(),
        llm=deps.get_llm(),
        trace_id=req.trace_id,
    )
    return combine_question(prefix, req.question)


async def _run_graph(req: QueryIn) -> dict[str, object]:
    """图执行 + LLM 故障收敛(同步/流式同口径:key 缺失/超时等友好返回)。"""
    try:
        graph = get_graph()
        # langgraph 成员签名自带库侧 Unknown,访问点豁免;运行时即 dict(边界 cast)
        final = cast(
            "dict[str, object]",
            await graph.ainvoke(  # pyright: ignore[reportUnknownMemberType]
                _initial_state(req)
            ),
        )
    except LlmError:
        # LLM 配置、网络或协议异常时返回可读错误，不抛出 500。
        return {"llm_unavailable": True}
    except PromptBudgetExceeded:
        # 提示词装配超预算(不可切段本身超窗)——可归因失败,禁假托
        # 「服务暂不可用」(真实原因是我方装配,运维按服务故障查不到东西)
        return {"prompt_budget_exceeded": True}
    return final


async def _query_stream_frames(state: AgentState, trace_id: str | None) -> AsyncIterator[str]:
    """问答图流式帧:custom 过程事件 + 终态 result;故障收敛为 result/error。"""
    final: dict[str, object] = {}
    try:
        graph = get_graph()
        # langgraph 成员签名自带库侧 Unknown,访问点豁免;chunk 守卫后收窄
        async for mode, chunk in graph.astream(  # pyright: ignore[reportUnknownMemberType]
            state, stream_mode=["updates", "custom"]
        ):
            frame = _consume_chunk(mode, chunk, final)
            if frame is not None:
                yield frame
    except LlmError:
        yield _sse_frame("result", _build_query_out({"llm_unavailable": True}).model_dump_json())
        return
    except PromptBudgetExceeded:
        yield _sse_frame(
            "result", _build_query_out({"prompt_budget_exceeded": True}).model_dump_json()
        )
        return
    except Exception:
        log.exception("流式问答图执行异常 trace_id=%s", trace_id)
        yield _sse_frame("error", _internal_error_frame())
        return
    yield _sse_frame("result", _build_query_out(final).model_dump_json())


@app.post("/query/stream", tags=["agent"])
async def query_stream(req: QueryIn) -> StreamingResponse:
    """问答图流式端点:custom 通道=节点过程事件,updates 通道累积终态;
    result 终态与同步 /query 同构(共用 _build_query_out);LLM 故障同同步
    口径走 result(success=false);意外异常收敛 error 终态不裸 500。"""
    return StreamingResponse(
        in_owned_task(_query_request_frames(req), req.trace_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _query_request_frames(req: QueryIn) -> AsyncIterator[str]:
    """在自有任务内完成附件预处理与问答图流,保证预处理阶段也可被中止。"""
    from kongming_agent.multimodal import AttachmentError

    try:
        req.question = await _combine_with_attachments(req)
    except AttachmentError as e:
        fail = _build_query_out({"error": str(e), "success": False})
        async for frame in _single_result_frames(fail):
            yield frame
        return
    async for frame in _query_stream_frames(_initial_state(req), req.trace_id):
        yield frame


class AbortQueryIn(BaseModel):
    """控制面请求中止一轮在途问答(nl2sql spec「在途问答中止(Agent 面)」)。"""

    trace_id: str = Field(min_length=1, max_length=64)


class AbortQueryOut(BaseModel):
    aborted: bool  # False=该标识未知或已结束(未在执行)


@app.post("/internal/abort-query", response_model=AbortQueryOut, tags=["internal"])
async def abort_query(req: AbortQueryIn) -> AbortQueryOut:
    """按 trace_id 中止该轮全部在途流式执行;幂等——未知或已结束返回未在执行。"""
    count = abort_inflight(req.trace_id)
    if count:
        log.info("在途问答已中止 trace_id=%s count=%d", req.trace_id, count)
    return AbortQueryOut(aborted=count > 0)


# ── ReAct 工具调用内核(与 8 节点图并存,终态同构) ──


@app.post("/query_react", response_model=QueryOut, tags=["agent"])
async def query_react(req: QueryReactIn) -> QueryOut:
    """执行 ReAct 问答并返回与 /query 同形的结果；启用用量采集时随响应返回明细。"""
    from kongming_agent.multimodal import AttachmentError

    collector: list[dict[str, object]] = []
    # collect_usage 自建活跃清单:with 内重绑,保证早返携带的与收集的是同一份。
    cm = collect_usage() if req.collect_usage else nullcontext(collector)
    with cm as collector:
        try:
            req.question = await _combine_with_attachments(req)  # 与普通问答共用附件处理。
            final = await _run_react(req)
        except AttachmentError as e:
            # 部分图片处理成功后仍保留已收集的用量记录。
            out = QueryOut(success=False, verdict="ERROR", summary="", error=str(e))
            out.usage_records = collector
            return out
    out = _build_query_out(final)
    out.usage_records = collector
    return out


async def _react_graph_frames(req: QueryReactIn, final: dict[str, object]) -> AsyncIterator[str]:
    """驱动 ReAct 图产出过程帧;异常交由外层统一构造唯一终态帧。"""
    graph = get_react_graph()
    # langgraph 成员签名自带库侧 Unknown,访问点豁免;chunk 守卫后收窄
    async for mode, chunk in graph.astream(  # pyright: ignore[reportUnknownMemberType]
        _initial_react_state(req),
        stream_mode=["updates", "custom"],
        config={"recursion_limit": react_recursion_limit()},
    ):
        frame = _consume_chunk(mode, chunk, final)
        if frame is not None:
            yield frame


async def _react_stream_frames(
    req: QueryReactIn, collector: list[dict[str, object]]
) -> AsyncIterator[str]:
    """ReAct 流式帧:过程事件 + 终态 result;收集器在生成器上下文内挂载。"""
    from kongming_agent.multimodal import AttachmentError

    # 收集器在生成器上下文内挂载/卸载:流式响应的迭代任务与端点 handler
    # 分属不同上下文,端点级 set 不传播到 gen(同步端点同款语义)。
    # 附件预处理同在 gen 内执行:vision 用量发生在 combine 段,
    # 挂载若晚于 combine 则该段收集缺位、用量绕过「响应携带」契约。
    cm = collect_usage() if req.collect_usage else nullcontext(collector)
    with cm as collector:
        try:
            req.question = await _combine_with_attachments(req)
        except AttachmentError as e:
            fail = _build_query_out({"error": str(e), "success": False})
            fail.verdict = "ERROR"  # 与同步端点早返同构(verdict 契约)
            fail.usage_records = collector  # 保留早返前已收集的用量。
            yield _sse_frame("result", fail.model_dump_json())
            return
        final: dict[str, object] = {}
        try:
            async for frame in _react_graph_frames(req, final):
                yield frame
        except LlmError:
            unavailable = _build_query_out({"llm_unavailable": True})
            unavailable.usage_records = collector
            yield _sse_frame("result", unavailable.model_dump_json())
            return
        except GraphRecursionError:
            capped = _build_query_out({"error": "工具调用步数超限,请缩小问题范围后重试"})
            capped.usage_records = collector
            yield _sse_frame("result", capped.model_dump_json())
            return
        except Exception:
            log.exception("ReAct 流式执行异常 trace_id=%s", req.trace_id)
            yield _sse_frame("error", _internal_error_frame())
            return
        out = _build_query_out(final)
        out.usage_records = collector  # bot 渠道流式化的同步入账口径
        yield _sse_frame("result", out.model_dump_json())


@app.post("/query_react/stream", tags=["agent"])
async def query_react_stream(req: QueryReactIn) -> StreamingResponse:
    """ReAct 流式端点:stage/tool_call/summary 过程事件 + result 终态(同构)。

    collect_usage=True 时挂 request 级收集器,与同步 /query_react 保持一致。
    流式接口也必须启用收集器,否则 bot 用量不会写入 usage_records。
    fire-and-forget);result 终态帧携带 usage_records。"""
    collector: list[dict[str, object]] = []
    return StreamingResponse(
        in_owned_task(_react_stream_frames(req, collector), req.trace_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

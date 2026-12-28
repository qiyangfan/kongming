"""控制面回调客户端(ADR-002:agent 获取数据与执行 SQL 的唯一途径)。

纪律:
- 全部请求携带 X-Internal-Token;agent 不持有任何数据库凭证;
- 回调按各自领域收敛错误;SQL 执行失败返回 verdict=ERROR,meta 内省失败返回 None
  (retrieve 降级空提示,nl2sql-agent spec「Schema 智能选取」);
- 检查点读取仅将 404 视为缺席,其他故障抛出 CheckpointReadError 以阻止任务重跑。
"""

import json
import logging
from dataclasses import dataclass, field
from functools import partial
from typing import Literal, cast
from urllib.parse import quote

import httpx

from kongming_agent.graph.state import DEFAULT_DATASOURCE_KEY, DEFAULT_TENANT_KEY
from kongming_agent.retry import (
    CALLBACK_MAX_ATTEMPTS,
    CALLBACK_RETRY_BASE_MS,
    CALLBACK_RETRY_MAX_WAIT_MS,
    call_with_retry,
    is_connect_phase_error,
)
from kongming_agent.schemagraph import SchemaGraph
from kongming_agent.settings import Settings

log = logging.getLogger(__name__)

Verdict = Literal["PASS", "BLOCKED", "ERROR"]

# 内部回调路由路径(与 api 侧路由装饰器一一对应;调用点引常量防路径字面串漂移)
INT_TASK_GRAPH_CHECKPOINT = "/internal/task/graph-checkpoint"
INT_TASK_GRAPH_CHECKPOINT_LATEST = "/internal/task/graph-checkpoint/latest"
INT_TASK_GRAPH_CHECKPOINT_WRITES = "/internal/task/graph-checkpoint/writes"
INT_TASK_GRAPH_CHECKPOINT_DELETE = "/internal/task/graph-checkpoint/delete"
INT_SQL_EXECUTE = "/internal/sql/execute"
INT_META_SCHEMA = "/internal/meta/schema"
INT_RAG_RETRIEVE = "/internal/rag/retrieve"
INT_LLM_USAGE = "/internal/llm-usage"
INT_TOOL_EXECUTE = "/internal/tool/execute"
INT_TASK_CONTEXT = "/internal/task/context"
INT_TASK_PLAN = "/internal/task/plan"
INT_TASK_STEPS = "/internal/task/steps"
INT_TASK_STEP_START = "/internal/task/step-start"
INT_TASK_STEP_RESULT = "/internal/task/step-result"
INT_TASK_FINISH = "/internal/task/finish"
INT_TASK_COLLAB_START = "/internal/task/collab-start"
INT_TASK_COLLAB_WORKER_START = "/internal/task/collab-worker-start"
INT_TASK_COLLAB_WORKER_RESULT = "/internal/task/collab-worker-result"
INT_TASK_COLLAB_FINISH = "/internal/task/collab-finish"
INT_TASK_COLLAB_TURN = "/internal/task/collab-turn"
INT_TASK_STEP_SUSPENDED = "/internal/task/step-suspended"
INT_TOOL_RESOLVE_CONFIRM = "/internal/tool/resolve-confirm"
INT_REPORT_PROGRESS = "/internal/report/progress"
INT_ATTACHMENT_CONTENT = "/internal/attachment/{att_id}/content"


class CheckpointReadError(RuntimeError):
    """检查点读取失败时阻止恢复流程重新执行步骤。"""


@dataclass(frozen=True)
class SqlExecuteOutcome:
    """/internal/sql/execute 的三态响应(HTTP 层异常已收敛为 ERROR)。"""

    verdict: Verdict
    reason: str | None = None
    columns: list[str] = field(default_factory=list[str])
    rows: list[list[object]] = field(default_factory=list[list[object]])
    duration_ms: int = 0


@dataclass(frozen=True)
class MetaColumn:
    name: str
    data_type: str
    comment: str


@dataclass(frozen=True)
class MetaTable:
    schema: str
    name: str
    comment: str
    columns: list[MetaColumn]


@dataclass(frozen=True)
class SchemaMeta:
    tables: list[MetaTable]
    truncated: bool


@dataclass(frozen=True)
class MetricHit:
    """语义层口径命中:标识/名称/口径表达式/修订时间。
    与 metric_hints 文字段同源(api 侧派生),零凭证透传。"""

    metric_id: str = ""
    metric_name: str = ""
    sql_template: str = ""
    updated_at: str | None = None


@dataclass(frozen=True)
class RagContext:
    """/internal/rag/retrieve 召回结果。schema_hint 空=零命中(回退内省)。
    relations_hint/metric_hints 语义段(空串=无注入)。
    metric_hits 结构化口径命中(空=无命中)。"""

    schema_hint: str
    history_sql: str = ""
    relations_hint: str = ""
    metric_hints: str = ""
    metric_hits: list[MetricHit] = field(default_factory=list[MetricHit])
    doc_hints: list[dict[str, str]] = field(default_factory=list[dict[str, str]])  # 文档段
    # 子句实体链接计划(旧控制面缺失=None;缺失时按无链接形态降级)
    doc_plan: dict[str, object] | None = None
    # 结构化 schema 图(旧控制面缺失=None;Agent 必须回退既有文本路径)
    schema_graph: SchemaGraph | None = None
    # skill-pack 投影段(空串=零包)
    skill_terms: str = ""
    skill_examples: str = ""
    skill_persona: str = ""


@dataclass(frozen=True)
class ToolExecuteOutcome:
    """/internal/tool/execute 的响应(HTTP 层异常已收敛为 status=error)。"""

    status: str  # executed / rejected / error / rate_limited / confirm_required
    reason: str | None = None
    result: dict[str, object] | None = None
    confirm_id: str | None = None


def _parse_metric_hits(raw: object) -> list[MetricHit]:
    """解析 metric_hits;非列表/非对象项静默跳过(旧响应兼容)。"""
    hits: list[MetricHit] = []
    if not isinstance(raw, list):
        return hits
    for h in cast("list[object]", raw):
        if not isinstance(h, dict):
            continue
        hm = cast("dict[str, object]", h)
        hits.append(
            MetricHit(
                metric_id=str(hm.get("metric_id") or ""),
                metric_name=str(hm.get("metric_name") or ""),
                sql_template=str(hm.get("sql_template") or ""),
                updated_at=(str(hm["updated_at"]) if hm.get("updated_at") is not None else None),
            )
        )
    return hits


def _json_of(resp: httpx.Response) -> dict[str, object] | None:
    data = resp.json()
    return cast("dict[str, object]", data) if isinstance(data, dict) else None


def _schema_graph_of(raw: object) -> SchemaGraph | None:
    """解析召回响应中的图;畸形按缺失处理(旧 schema_hint 路径回退)。"""
    if not isinstance(raw, dict):
        return None
    try:
        return SchemaGraph.from_dict(cast("dict[str, object]", raw))
    except (TypeError, ValueError):
        log.warning("rag_retrieve schema_graph 解析失败,按无图回退")
        return None


class _ApiBase:
    """控制面 HTTP 底座:出站地址/内部令牌与分层重试策略。"""

    def __init__(self, settings: Settings) -> None:
        self._base = settings.api_base_url.rstrip("/")
        self._timeout = settings.api_timeout_sec
        self._headers = {"X-Internal-Token": settings.internal_token or ""}
        self._client: httpx.AsyncClient | None = None

    async def _post(self, path: str, payload: dict[str, object]) -> httpx.Response:
        """控制面 POST(只读类回调入口;分层重试):仅**连接层未送达**失败
        按回调预算快重试——读超时=已送达,执行副作用不可假定幂等,
        不重发;5xx 语义上亦已送达。report_usage/tool_execute 走 _post_once
        (任何失败都不重试)。"""
        return await call_with_retry(
            partial(self._post_once, path, payload),
            max_attempts=CALLBACK_MAX_ATTEMPTS,
            base_delay_ms=CALLBACK_RETRY_BASE_MS,
            max_wait_ms=CALLBACK_RETRY_MAX_WAIT_MS,
            is_transient=is_connect_phase_error,
        )

    def _http(self) -> httpx.AsyncClient:
        """进程内复用的持久连接池:懒建于首次出站,绑定实例生命周期。
        同一 ApiClient 的所有回调共享连接(避免每请求重新握手)。"""
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base, timeout=self._timeout, headers=self._headers
            )
        return self._client

    async def aclose(self) -> None:
        """关闭持久连接池;仅 deps 层按 loop 生命周期调用,请求路径不触碰。"""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _post_once(self, path: str, payload: dict[str, object]) -> httpx.Response:
        return await self._http().post(path, json=payload)

    async def _put_once(self, path: str, payload: dict[str, object]) -> httpx.Response:
        return await self._http().put(path, json=payload)

    async def _send_post(
        self,
        path: str,
        payload: dict[str, object],
        *,
        once: bool = False,
        label: str,
        catch: type[BaseException] = httpx.HTTPError,
    ) -> httpx.Response | None:
        """统一出站 POST:once=副作用不可重发(单次语义);连接层异常收敛
        None 并按 label 记日志(各回调的降级契约由此单点承载)。"""
        try:
            return await (self._post_once(path, payload) if once else self._post(path, payload))
        except catch as e:
            log.warning("%s 回调异常: %s", label, e)
            return None

    async def _send_put(
        self,
        path: str,
        payload: dict[str, object],
        *,
        label: str,
        catch: type[BaseException] = httpx.HTTPError,
    ) -> httpx.Response | None:
        """检查点写入 PUT(单次语义,失败返回 None 由适配器降级)。"""
        try:
            return await self._put_once(path, payload)
        except catch as e:
            log.warning("%s 回调异常: %s", label, e)
            return None

    async def _send_get(
        self,
        path: str,
        params: dict[str, str],
        *,
        once: bool = False,
        label: str,
        catch: type[BaseException] = httpx.HTTPError,
    ) -> httpx.Response | None:
        """统一出站 GET(与 _send_post 同口径)。"""
        try:
            return await (
                self._get_once(path, params) if once else self._get_retryable(path, params)
            )
        except catch as e:
            log.warning("%s 回调异常: %s", label, e)
            return None

    async def _get_retryable(self, path: str, params: dict[str, str]) -> httpx.Response:
        """控制面只读 GET;连接层重试口径同 _post。"""
        return await call_with_retry(
            partial(self._get_once, path, params),
            max_attempts=CALLBACK_MAX_ATTEMPTS,
            base_delay_ms=CALLBACK_RETRY_BASE_MS,
            max_wait_ms=CALLBACK_RETRY_MAX_WAIT_MS,
            is_transient=is_connect_phase_error,
        )

    async def _get_once(self, path: str, params: dict[str, str]) -> httpx.Response:
        return await self._http().get(path, params=params)


class _CheckpointApi(_ApiBase):
    """图级检查点读写(控制面只存不透明数据)。"""

    async def graph_checkpoint_put(
        self,
        *,
        tenant_key: str,
        thread_id: str,
        checkpoint_ns: str,
        kind: str,
        checkpoint_id: str | None,
        task_id: str,
        step_id: str,
        payload_type: str,
        payload: bytes,
    ) -> bool:
        """检查点/部分写入落控制面(graph-checkpoint spec)。失败返回 False
        (适配器降级,不抛断执行主路径);不走重试——blob 重复行无害但
        部分写入重复会造成恢复期重复观察,单次语义最诚实。"""
        import base64 as _b64

        resp = await self._send_put(
            INT_TASK_GRAPH_CHECKPOINT,
            {
                "tenant_key": tenant_key,
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "kind": kind,
                "checkpoint_id": checkpoint_id,
                "task_id": task_id,
                "step_id": step_id,
                "payload_type": payload_type,
                "payload_b64": _b64.b64encode(payload).decode("ascii"),
            },
            label="检查点写入",
        )
        return resp is not None and resp.status_code == 200

    async def graph_checkpoint_latest(
        self, *, tenant_key: str, thread_id: str, checkpoint_ns: str
    ) -> dict[str, object] | None:
        """取线程最新快照;仅 404 表示缺席,其他失败抛 CheckpointReadError。"""

        try:
            resp = await self._get_retryable(
                INT_TASK_GRAPH_CHECKPOINT_LATEST,
                params={
                    "tenant_key": tenant_key,
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                },
            )
        except httpx.HTTPError as e:
            raise CheckpointReadError("检查点读取回调失败") from e
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise CheckpointReadError(f"检查点读取返回 HTTP {resp.status_code}")
        try:
            data = _json_of(resp)
        except ValueError as e:
            raise CheckpointReadError("检查点读取响应不是有效 JSON") from e
        if data is None:
            raise CheckpointReadError("检查点读取响应不是 JSON 对象")
        return {
            "checkpoint_id": data.get("checkpoint_id"),
            "payload_type": data.get("payload_type"),
            "payload_b64": data.get("payload_b64"),
        }

    async def graph_checkpoint_writes(
        self, *, tenant_key: str, thread_id: str, checkpoint_ns: str, checkpoint_id: str
    ) -> list[dict[str, object]]:

        try:
            resp = await self._get_retryable(
                INT_TASK_GRAPH_CHECKPOINT_WRITES,
                params={
                    "tenant_key": tenant_key,
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": checkpoint_id,
                },
            )
        except httpx.HTTPError as e:
            raise CheckpointReadError("检查点待写入读取回调失败") from e
        if resp.status_code != 200:
            raise CheckpointReadError(f"检查点待写入读取返回 HTTP {resp.status_code}")
        try:
            data = _json_of(resp)
        except ValueError as e:
            raise CheckpointReadError("检查点待写入响应不是有效 JSON") from e
        if data is None or not isinstance(data.get("writes"), list):
            raise CheckpointReadError("检查点待写入响应缺少 writes 列表")
        out: list[dict[str, object]] = []
        for r in cast("list[object]", data["writes"]):
            if not isinstance(r, dict):
                raise CheckpointReadError("检查点待写入响应包含无效记录")
            row = cast("dict[str, object]", r)
            out.append(
                {
                    "write_task_id": row.get("write_task_id"),
                    "payload_type": row.get("payload_type"),
                    "payload_b64": row.get("payload_b64"),
                }
            )
        return out

    async def graph_checkpoint_delete_thread(self, *, tenant_key: str, thread_id: str) -> bool:
        resp = await self._send_post(
            INT_TASK_GRAPH_CHECKPOINT_DELETE,
            {"tenant_key": tenant_key, "thread_id": thread_id},
            once=True,
            label="检查点清理",
        )
        return resp is not None and resp.status_code == 200


class ApiClient(_CheckpointApi):
    async def sql_execute(
        self,
        *,
        trace_id: str,
        tenant_key: str,
        sql_text: str,
        user_id: str | None = None,
        question: str | None = None,
        datasource_key: str = DEFAULT_DATASOURCE_KEY,
    ) -> SqlExecuteOutcome:
        payload: dict[str, object] = {
            "trace_id": trace_id,
            "tenant_key": tenant_key,
            "datasource_key": datasource_key,
            "sql_text": sql_text,
            "user_id": user_id,
            "question": question,
        }
        try:
            resp = await self._post(INT_SQL_EXECUTE, payload)
        except httpx.HTTPError as e:
            log.warning("sql_execute 回调异常: %s", e)
            return SqlExecuteOutcome(verdict="ERROR", reason=f"控制面不可达: {e}")
        if resp.status_code != 200:
            # 租户非法/绑定失败/数据源不支持等 HTTP 拒绝:重试无意义但语义非权限拦截,
            # 收敛 ERROR 让 selfheal 走有限重试后终止(计数即保护)
            return SqlExecuteOutcome(verdict="ERROR", reason=f"控制面拒绝(HTTP {resp.status_code})")
        # httpx resp.json 返回 Any,边界处一次收窄(运行时即 dict,cast 零行为变化)
        data = cast("dict[str, object]", resp.json())
        return SqlExecuteOutcome(
            verdict=cast("Verdict", data["verdict"]),
            reason=cast("str | None", data.get("reason")),
            columns=list(cast("list[str]", data.get("columns") or [])),
            rows=[
                list(cast("list[object]", r)) for r in cast("list[object]", data.get("rows") or [])
            ],
            duration_ms=int(cast("int | float | str", data.get("duration_ms")) or 0),
        )

    async def fetch_schema(
        self, *, tenant_key: str, datasource_key: str = DEFAULT_DATASOURCE_KEY
    ) -> SchemaMeta | None:
        """租户 schema 内省;任何失败返回 None(retrieve 降级空提示,不抛错)。"""
        resp = await self._send_post(
            INT_META_SCHEMA,
            {"tenant_key": tenant_key, "datasource_key": datasource_key},
            label="fetch_schema",
        )
        if resp is None or resp.status_code != 200:
            log.warning("fetch_schema 被拒或不可达")
            return None
        data = cast("dict[str, object]", resp.json())
        tables = [
            MetaTable(
                schema=str(t.get("schema") or ""),
                name=str(t.get("name") or ""),
                comment=str(t.get("comment") or ""),
                columns=[
                    MetaColumn(
                        name=str(c.get("name") or ""),
                        data_type=str(c.get("data_type") or ""),
                        comment=str(c.get("comment") or ""),
                    )
                    for c in cast("list[dict[str, object]]", t.get("columns") or [])
                ],
            )
            for t in cast("list[dict[str, object]]", data.get("tables") or [])
        ]
        return SchemaMeta(tables=tables, truncated=bool(data.get("truncated")))

    async def rag_retrieve(
        self,
        *,
        tenant_key: str,
        datasource_key: str,
        question: str,
        history: list[str] | None = None,
        user_id: str | None = None,
    ) -> RagContext | None:
        """三路召回:问句用 understand 产出的改写问句(语义完整);
        多轮继承:history 末条走继承路补上轮依赖表;任何失败返回
        None(retrieve 回退实时内省,不抛错)。
        调用者身份随负载透传(可见集合=公共∪所在团队,控制面收敛);
        缺省不携带=纯公共形态(既有调用)。"""
        payload: dict[str, object] = {
            "tenant_key": tenant_key,
            "datasource_key": datasource_key,
            "question": question,
        }
        if history:
            payload["history"] = history
        if user_id:
            payload["user_id"] = user_id
        resp = await self._send_post(INT_RAG_RETRIEVE, payload, label="rag_retrieve")
        if resp is None or resp.status_code != 200:
            log.warning("rag_retrieve 被拒或不可达")
            return None
        try:
            data = cast("dict[str, object]", resp.json())
        except ValueError:
            # 200 但非 JSON(网关回 HTML 错误页等):按失败回退内省,不裸抛
            log.warning("rag_retrieve 响应非 JSON,回退实时内省")
            return None
        hits = _parse_metric_hits(data.get("metric_hits"))
        graph = _schema_graph_of(data.get("schema_graph"))
        raw_plan = data.get("doc_plan")
        doc_plan = cast("dict[str, object]", raw_plan) if isinstance(raw_plan, dict) else None
        return RagContext(
            schema_hint=str(data.get("schema_hint") or ""),
            history_sql=str(data.get("history_sql") or ""),
            relations_hint=str(data.get("relations_hint") or ""),
            metric_hints=str(data.get("metric_hints") or ""),
            metric_hits=hits,
            schema_graph=graph,
            skill_terms=str(data.get("skill_terms") or ""),
            skill_examples=str(data.get("skill_examples") or ""),
            skill_persona=str(data.get("skill_persona") or ""),
            doc_plan=doc_plan,
            doc_hints=[
                {
                    "source_ref": str(cast("dict[str, object]", h).get("source_ref") or ""),
                    "content": str(cast("dict[str, object]", h).get("content") or ""),
                    # 引用键由父块主键派生;缺失时保持空值,来源说明回退 source_ref
                    "citation_key": str(cast("dict[str, object]", h).get("citation_key") or ""),
                }
                for h in cast("list[object]", data.get("doc_hints") or [])
                if isinstance(h, dict)
            ],
        )

    async def report_usage(self, records: list[dict[str, object]]) -> None:
        """LLM 用量上报:fire-and-forget;任何失败仅日志(统计口径非计费)。
        不走 _post 重试包装——重复落库,任何失败都不重发。"""
        resp = await self._send_post(
            INT_LLM_USAGE, {"records": records}, once=True, label="usage 上报", catch=Exception
        )
        if resp is not None and resp.status_code != 200:
            log.warning("usage 上报非 200: HTTP %s(丢弃)", resp.status_code)

    async def tool_execute(
        self,
        *,
        trace_id: str,
        tenant_key: str,
        datasource_key: str,
        user_id: str | None,
        tool_name: str,
        args: dict[str, object],
        channel: str = "chat",
    ) -> ToolExecuteOutcome:
        """通用工具执行回调:agent 只传工具名/参数/上下文,零凭证(ADR-002)。

        HTTP 层异常(超时/断连/5xx)收敛 status=error 喂回 LLM,不裸抛。
        不走 _post 重试包装——工具副作用不假定幂等,任何失败都不重发。
        """
        try:
            resp = await self._post_once(
                INT_TOOL_EXECUTE,
                {
                    "trace_id": trace_id,
                    "tenant_key": tenant_key,
                    "datasource_key": datasource_key,
                    "user_id": user_id,
                    "tool_name": tool_name,
                    "args": args,
                    "channel": channel,
                },
            )
        except httpx.HTTPError as e:
            log.warning("tool_execute 回调异常: %s", e)
            return ToolExecuteOutcome(status="error", reason=f"控制面不可达: {e}")
        if resp.status_code != 200:
            return ToolExecuteOutcome(status="error", reason=f"控制面拒绝(HTTP {resp.status_code})")
        try:
            data = cast("dict[str, object]", resp.json())
        except ValueError:
            log.warning("tool_execute 响应非 JSON,按错误观察喂回")
            return ToolExecuteOutcome(status="error", reason="控制面响应畸形")
        # 守卫后收窄:isinstance(dict) 产物键型仍 Unknown,cast 后再入构造
        result_raw = data.get("result")
        return ToolExecuteOutcome(
            status=str(data.get("status") or "error"),
            reason=cast("str | None", data.get("reason")),
            result=cast("dict[str, object]", result_raw) if isinstance(result_raw, dict) else None,
            confirm_id=cast("str | None", data.get("confirm_id")),
        )

    async def task_context(self, *, task_id: str, tenant_key: str) -> dict[str, object] | None:
        """worker 续读回调:GET /internal/task/context。降级契约:不可达/
        非 200/坏报文返回 None 永不抛(调用侧按错误观察喂回 LLM)。"""
        resp = await self._send_get(
            INT_TASK_CONTEXT,
            {"task_id": task_id, "tenant_key": tenant_key},
            once=True,
            label="任务续读",
            catch=Exception,
        )
        if resp is None or resp.status_code != 200:
            return None
        try:
            data = json.loads(resp.text)
        except ValueError:
            return None
        return cast("dict[str, object]", data) if isinstance(data, dict) else None

    async def task_plan(
        self, *, task_id: str, tenant_key: str, steps: list[dict[str, object]]
    ) -> list[dict[str, object]] | None:
        """计划回写:返回落库后的步骤清单(含 id);被拒返回 None。"""
        resp = await self._send_post(
            INT_TASK_PLAN,
            {"task_id": task_id, "tenant_key": tenant_key, "steps": steps},
            once=True,
            label="task_plan",
        )
        if resp is None:
            return None
        if resp.status_code == 409:
            return []  # 步骤已存在(续跑):编排器改读既有清单
        if resp.status_code != 200:
            log.warning("task_plan 非 200: HTTP %s", resp.status_code)
            return None
        data = _json_of(resp)
        items = (data or {}).get("steps")
        out: list[dict[str, object]] = []
        if isinstance(items, list):
            out = [dict(cast("dict[str, object]", i)) for i in cast("list[object]", items)]
        return out

    async def task_steps(self, *, task_id: str, tenant_key: str) -> list[dict[str, object]] | None:
        """步骤清单读取(续跑路径;任何失败返回 None)。"""
        resp = await self._send_get(
            INT_TASK_STEPS,
            params={"task_id": task_id, "tenant_key": tenant_key},
            once=True,
            label="task_steps",
        )
        if resp is None or resp.status_code != 200:
            return None
        data = _json_of(resp)
        items = (data or {}).get("steps")
        if not isinstance(items, list):
            return []
        return [
            cast("dict[str, object]", i) for i in cast("list[object]", items) if isinstance(i, dict)
        ]

    async def task_step_start(
        self, *, task_id: str, tenant_key: str, step_id: str, epoch: int = 0
    ) -> dict[str, object] | None:
        """步骤启动决策(execute/await_approval/pause/skip/abort);HTTP 层异常=None。"""
        resp = await self._send_post(
            INT_TASK_STEP_START,
            {
                "task_id": task_id,
                "tenant_key": tenant_key,
                "step_id": step_id,
                "epoch": epoch,
            },
            once=True,
            label="task_step_start",
        )
        return _json_of(resp) if resp is not None and resp.status_code == 200 else None

    async def task_step_result(self, **kw: object) -> dict[str, object] | None:
        """步骤结果回写(证据驱动;控制面返回 continue/reject 决策)。"""
        resp = await self._send_post(
            INT_TASK_STEP_RESULT, dict(kw), once=True, label="task_step_result"
        )
        return _json_of(resp) if resp is not None and resp.status_code == 200 else None

    async def task_finish(
        self,
        *,
        task_id: str,
        tenant_key: str,
        status: str,
        fail_reason: str | None,
        epoch: int = 0,
    ) -> bool:
        """任务终态回写(DONE/FAILED);失败仅日志(终态另有兜底路径)。"""
        resp = await self._send_post(
            INT_TASK_FINISH,
            {
                "task_id": task_id,
                "tenant_key": tenant_key,
                "epoch": epoch,
                "status": status,
                "fail_reason": fail_reason,
            },
            once=True,
            label="task_finish",
        )
        return resp is not None and resp.status_code == 204

    # ── 协作账本回调(开账 fail-closed,worker 行/终态尽力而为)──

    async def collab_start(
        self, *, task_id: str, tenant_key: str, step_id: str, depth: int = 1
    ) -> dict[str, object] | None:
        """协作开账:返回 {run_id, topology}(拓扑以控制面库内声明为准);
        开账失败返回 None(调用方 fail-closed——无账不执行,防游离协作面)。"""
        resp = await self._send_post(
            INT_TASK_COLLAB_START,
            {
                "task_id": task_id,
                "tenant_key": tenant_key,
                "step_id": step_id,
                "depth": depth,
            },
            once=True,
            label="collab_start",
        )
        return _json_of(resp) if resp is not None and resp.status_code == 200 else None

    async def collab_worker_start(
        self,
        *,
        task_id: str,
        tenant_key: str,
        run_id: str,
        worker_no: int,
        subgoal: str,
        bot_key: str | None,
        trace_id: str,
    ) -> bool:
        """worker 派发落账;失败仅日志(账本尽力而为,执行照常)。"""
        resp = await self._send_post(
            INT_TASK_COLLAB_WORKER_START,
            {
                "task_id": task_id,
                "tenant_key": tenant_key,
                "run_id": run_id,
                "worker_no": worker_no,
                "subgoal": subgoal[:2000],
                "bot_key": bot_key,
                "trace_id": trace_id[:64],
            },
            once=True,
            label="collab_worker_start",
        )
        return resp is not None and resp.status_code == 204

    async def collab_worker_result(
        self,
        *,
        task_id: str,
        tenant_key: str,
        run_id: str,
        worker_no: int,
        status: str,
        conclusion: dict[str, object],
        evidence: dict[str, object],
        usage: dict[str, object],
        trace_id: str,
    ) -> bool:
        """worker 终态回写(用量按 worker 归集);失败仅日志。"""
        resp = await self._send_post(
            INT_TASK_COLLAB_WORKER_RESULT,
            {
                "task_id": task_id,
                "tenant_key": tenant_key,
                "run_id": run_id,
                "worker_no": worker_no,
                "status": status,
                "conclusion": conclusion,
                "evidence": evidence,
                "usage": usage,
                "trace_id": trace_id[:64],
            },
            once=True,
            label="collab_worker_result",
        )
        return resp is not None and resp.status_code == 204

    async def collab_finish(
        self,
        *,
        task_id: str,
        tenant_key: str,
        run_id: str,
        verdict: str,
        pending_count: int,
        dissent: bool,
        summary: str,
    ) -> dict[str, object] | None:
        """协作运行终态回写;失败仅日志(重跑/取消路径收敛账本)。"""
        resp = await self._send_post(
            INT_TASK_COLLAB_FINISH,
            {
                "task_id": task_id,
                "tenant_key": tenant_key,
                "run_id": run_id,
                "verdict": verdict,
                "pending_count": pending_count,
                "dissent": dissent,
                "summary": summary[:8000],
            },
            once=True,
            label="collab_finish",
        )
        return _json_of(resp) if resp is not None and resp.status_code == 200 else None

    async def collab_turn(
        self,
        *,
        task_id: str,
        tenant_key: str,
        run_id: str,
        round_no: int,
        worker_no: int,
        kind: str,
        content: dict[str, object],
        evidence: dict[str, object],
        usage: dict[str, object],
        trace_id: str,
    ) -> bool:
        """圆桌轮次上账(追加只写);失败仅日志(账本尽力而为)。"""
        resp = await self._send_post(
            INT_TASK_COLLAB_TURN,
            {
                "task_id": task_id,
                "tenant_key": tenant_key,
                "run_id": run_id,
                "round_no": round_no,
                "worker_no": worker_no,
                "kind": kind,
                "content": content,
                "evidence": evidence,
                "usage": usage,
                "trace_id": trace_id[:64],
            },
            once=True,
            label="collab_turn",
        )
        return resp is not None and resp.status_code == 204

    async def task_step_suspended(
        self,
        *,
        task_id: str,
        tenant_key: str,
        step_id: str,
        epoch: int | None,
        confirm_id: str,
        tool_name: str,
        summary: str,
        thread_id: str,
    ) -> dict[str, object] | None:
        """创建或复用确认记录，并将任务和步骤置为 AWAITING_APPROVAL；409 状态冲突按幂等结果处理。"""
        resp = await self._send_post(
            INT_TASK_STEP_SUSPENDED,
            {
                "task_id": task_id,
                "tenant_key": tenant_key,
                "step_id": step_id,
                "epoch": epoch,
                "confirm_id": confirm_id,
                "tool_name": tool_name,
                "summary": summary,
                "thread_id": thread_id,
            },
            label="挂起上账",
        )
        if resp is None:
            return None
        if resp.status_code == 409:
            data = _json_of(resp)
            detail = str(data.get("detail") or "") if isinstance(data, dict) else ""
            return {"status": "conflict", "detail": detail}
        if resp.status_code != 200:
            return None
        data = _json_of(resp)
        return data if isinstance(data, dict) else None

    async def tool_resolve_confirm(
        self, *, tenant_key: str, user_id: str | None, confirm_id: str, decision: str
    ) -> dict[str, object] | None:
        """任务通道确认兑现:决策 → 动作执行/拒绝观察(全量复校在控制面)。"""
        resp = await self._send_post(
            INT_TOOL_RESOLVE_CONFIRM,
            {
                "tenant_key": tenant_key,
                "user_id": user_id,
                "confirm_id": confirm_id,
                "decision": decision,
            },
            once=True,
            label="确认兑现",
        )
        if resp is None:
            return None
        if resp.status_code != 200:
            return {"status": "error", "reason": f"控制面拒绝(HTTP {resp.status_code})"}
        data = _json_of(resp)
        return data if isinstance(data, dict) else None

    async def report_progress(
        self, *, report_id: str, phase: str, tenant_key: str = DEFAULT_TENANT_KEY
    ) -> None:
        """回写报告生成进度。失败只记录日志，不影响报告生成。"""
        resp = await self._send_post(
            INT_REPORT_PROGRESS,
            {"report_id": report_id, "phase": phase, "tenant_key": tenant_key},
            once=True,
            label="report_progress",
            catch=Exception,
        )
        if resp is not None and resp.status_code not in (200, 204):
            log.warning("report_progress 非 2xx: HTTP %s", resp.status_code)

    async def attachment_content(
        self, att_id: str, *, tenant_key: str, user_id: str
    ) -> tuple[str, bytes] | None:
        """一次性取附件内容(内部端点绑定复校+消费语义);
        404/异常 → None(由调用方 fail-closed 文案化)。同 _post 的
        连接层分层重试口径(读超时=已送达,不重发)。"""
        resp = await self._send_get(
            INT_ATTACHMENT_CONTENT.format(att_id=quote(att_id, safe="")),
            params={"tenant_key": tenant_key, "user_id": user_id},
            label="附件取用",
        )
        if resp is None or resp.status_code != 200:
            return None
        return resp.headers.get("content-type", "image/png").split(";")[0], resp.content

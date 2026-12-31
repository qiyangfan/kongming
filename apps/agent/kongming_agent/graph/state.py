"""LangGraph 问答状态与结果模型。"""

from typing import Final, NotRequired, TypedDict

from pydantic import BaseModel

# 执行裁决三态(运行时比较一律引常量,防字面串漂移)。单源放本模块:
# 纯数据模块无传输依赖,apiclient 与 roundtable 编排核心都可引用
# (roundtable 的结构断言禁现 apiclient 字样);apiclient 的 Verdict Literal 与此同步
VERDICT_PASS: Final = "PASS"  # noqa: S105  # 裁决字面值,非凭据
VERDICT_BLOCKED: Final = "BLOCKED"
VERDICT_ERROR: Final = "ERROR"

# 内置缺省键(控制面/agent 两端约定的内置数据源与缺省租户;api 侧
# kongming.datasource.models.DEFAULT_DATASOURCE_KEY 同值,跨进程各自定义)
DEFAULT_DATASOURCE_KEY: Final = "default"
DEFAULT_TENANT_KEY: Final = "default"

# 终态分类(end_reason 取值域;比较一律引常量,防字面串漂移)。
# 三键协议:终态要么带 END_* 常量,要么带空串——空串=清空终态标记继续重试
# (graph/nodes.py summarize 前的重置);消费方(build.py 短路路由、diagnostics
# 失败归因)只识别 END_NO_DATA/END_BLOCKED/END_RETRY_EXHAUSTED(预算耗尽,
# 自救重试上限打满,由路由收束为失败终态),其余取值视为未终态。
# 新增早退场景必须复用三键之一表达终态,不得另造 end_reason 字面值——
# 消费方按白名单识别,新字面值会被当作未终态放行,短路路由失效。
END_NO_DATA = "no_data"
END_BLOCKED = "blocked"
# 预算耗尽(selfheal 重试上限打满)——无常量前以字面值散落,收编防漂移
END_RETRY_EXHAUSTED = "retry_exhausted"

# 意图路由取值域(nodes/streams 共引,避免 streams→nodes 反向依赖成环)。
# chitchat 为兜底态:完全不携带取数意图的输入由语义判定收口
# (词表直通漏网的兜底层,spec「闲聊语义兜底判定」)
INTENT_DATA = "data"
INTENT_KNOWLEDGE = "knowledge"
INTENT_FUSED = "fused"
INTENT_CHITCHAT = "chitchat"
VALID_INTENTS: tuple[str, ...] = (INTENT_DATA, INTENT_KNOWLEDGE, INTENT_FUSED, INTENT_CHITCHAT)

# 文档父块合并与提示注入上限:召回 top-20;子查询只补未占满的名额
DOC_HINT_LIMIT = 20

# 兜底轮分类(诊断字段,随 QueryOut 回传、api 落库;CHITCHAT=复语直通或
# 语义判定闲聊,CLARIFY=歧义澄清早退)
FALLBACK_CHITCHAT = "CHITCHAT"
FALLBACK_CLARIFY = "CLARIFY"


class ExecutionResult(BaseModel):
    """控制面执行路由三态响应的 state 载体(与 sql-execution spec 对齐)。"""

    verdict: str  # PASS / BLOCKED / ERROR
    reason: str | None = None
    columns: list[str] = []
    rows: list[list[object]] = []
    duration_ms: int = 0


class ValidationResult(BaseModel):
    """validate 节点本地预检结果。permission_block=True 即权限类,直接终态不重试。"""

    passed: bool
    permission_block: bool = False
    reason: str = ""


class AgentState(TypedDict, total=False):
    trace_id: str
    tenant_key: str
    datasource_key: str
    user_id: NotRequired[str | None]
    question: str  # 原始问句(审计/喂回以此为准)
    history: list[str]  # 多轮上下文:user 问句列表,旧→新(指代消解用)
    resolved_question: NotRequired[str]  # understand 产物(指代消解后)
    schema_hint: NotRequired[str]  # retrieve 产物(拼好的 schema 提示文本)
    schema_graph: NotRequired[dict[str, object]]  # retrieve 产物(结构化图;缺失=旧路径)
    history_sql: NotRequired[str]  # retrieve 产物(召回的历史成功 SQL 段)
    generated_sql: NotRequired[str]  # generate 产物
    validation: NotRequired[ValidationResult]  # validate 产物(本地预检)
    # 归属路径不唯一时的口径说明(validate 产物;summarize 原样附到回答,不经模型)
    attribution_notes: NotRequired[list[str]]
    execution: NotRequired[ExecutionResult]  # execute 产物(回调)
    error: NotRequired[str]  # selfheal 写入,喂回 generate
    retry_count: NotRequired[int]
    summary: NotRequired[str]
    insights: NotRequired[list[dict[str, str]]]
    stats: NotRequired[dict[str, object]]
    compute_values: NotRequired[list[float]]  # 本轮计算工具返回值(可信数值源)
    compute_slots: NotRequired[dict[str, float]]  # 计算工具具名结果(calc.* 槽位)
    end_reason: NotRequired[str]  # 终态分类(取值域见 END_* 常量;空串=清除继续重试)
    memory_hint: NotRequired[str]  # 召回的用户已知信息段(控制面注入)
    history_summary: NotRequired[str]  # 更早轮次概要(控制面后端补全注入)
    relations_hint: NotRequired[str]  # 召回集合内 JOIN path 段
    metric_hints: NotRequired[str]  # 命中指标口径段
    metric_hits: NotRequired[list[dict[str, str | None]]]  # 结构化口径命中(空=无命中)
    # 文档道结构化来源(citation_key/source_ref/doc_name;空=SQL 道/无命中)
    sources: NotRequired[list[dict[str, str]]]
    related_references: NotRequired[list[dict[str, str]]]
    skill_terms: NotRequired[str]  # Skill Pack 术语段
    skill_examples: NotRequired[str]  # 黄金示例段(禁令前缀)
    fallback_type: NotRequired[str]  # 兜底轮分类(闲聊/澄清;诊断字段)
    clarify_options: NotRequired[list[str]]  # 仅澄清早退携带的自足问句候选(瞬时字段)
    # 上一轮兜底分类(控制面随载荷注入;CLARIFY 时本轮不再命中澄清,防循环)
    last_fallback: NotRequired[str]
    # 上一轮澄清问句(控制面随载荷注入;与用户补充回答一起做指代消解)
    last_clarification: NotRequired[str]
    skill_persona: NotRequired[str]  # 人设段
    doc_hints: NotRequired[list[dict[str, str]]]  # 文档段(source_ref+content)
    # 子句实体链接计划(控制面内部响应;缺失=旧控制面,按无链接降级)
    doc_plan: NotRequired[dict[str, object]]
    # 答案级二次取证:缺失子句/首次答案快照/是否已补检
    doc_missing_clauses: NotRequired[list[dict[str, object]]]
    doc_retake_count: NotRequired[int]
    doc_retake_done: NotRequired[bool]
    doc_gap_queries: NotRequired[list[str]]
    doc_first_summary: NotRequired[str]
    doc_first_sources: NotRequired[list[dict[str, str]]]
    doc_first_related_references: NotRequired[list[dict[str, str]]]
    doc_first_coverage: NotRequired[int]
    # 意图帧产出的文档子查询(仅知识/融合态);retrieve 用于并行补检合并
    doc_subqueries: NotRequired[list[str]]
    has_attachments: NotRequired[bool]  # 当前请求是否含图片附件，用于问答分流。
    # 三态意图路由(route_intent 产物)。intent 缺席=LLM 失败/超时/低置信
    # 缺少 intent 时，分流会沿用规则词表并检查多轮上下文。
    intent: NotRequired[str]  # data / knowledge / fused(取值域见 VALID_INTENTS)
    intent_source: NotRequired[str]  # 判定来源 llm(诊断;只进 trace 不入响应)
    intent_confidence: NotRequired[float]  # LLM 置信(0~1)
    intent_reason: NotRequired[str]  # 判定依据一句话(入 trace)


def fused_takes_over(state: AgentState) -> bool:
    """融合道接手判定(单源谓词):intent=fused 且 SQL 通道 PASS 且结果
    非空且文档命中,四条件合取——_after_summarize 条件边、流式 summary 抑制
    与 fused_answer 前置复核三处共用(判据漂移即「数据稿被吞」或「双稿拼接」,
    故收敛单点)。"""
    if state.get("intent") != INTENT_FUSED:
        return False
    execution = state.get("execution")
    if execution is None or execution.verdict != VERDICT_PASS or not execution.rows:
        return False
    return bool(state.get("doc_hints"))

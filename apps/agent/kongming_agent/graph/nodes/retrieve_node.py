"""schema 召回节点:RAG 优先,零命中/失败回退实时内省,表级预筛。"""

from collections.abc import Sequence
from typing import cast

from kongming_agent import deps
from kongming_agent.apiclient import MetricHit, RagContext, SchemaMeta
from kongming_agent.graph.doc_plan import (
    doc_plan_clauses,
    recall_doc_hints,
)
from kongming_agent.graph.question import effective_question
from kongming_agent.graph.state import DEFAULT_DATASOURCE_KEY, AgentState
from kongming_agent.graph.streams import emit_event
from kongming_agent.graph.table_prune import prune_schema
from kongming_agent.settings import Settings


def format_schema_hint(meta: SchemaMeta) -> str:
    """内省结果 → 提示文本(纯函数,可测);截断标志显式透传。"""
    lines: list[str] = []
    for t in meta.tables:
        header = f"表 {t.schema}.{t.name}"
        if t.comment:
            header += f"：{t.comment}"
        lines.append(header)
        for c in t.columns:
            col = f"  - {c.name} {c.data_type}"
            if c.comment:
                col += f"（{c.comment}）"
            lines.append(col)
    if meta.truncated:
        lines.append(f"（表数量超上限，仅列前 {len(meta.tables)} 张）")
    return "\n".join(lines)


def _metric_hit_dicts(hits: Sequence[MetricHit]) -> list[dict[str, str | None]]:
    """MetricHit 域对象 → state 字典投影(纯函数;空列表=零命中)。"""
    return [
        {
            "metric_id": h.metric_id,
            "metric_name": h.metric_name,
            "sql_template": h.sql_template,
            "updated_at": h.updated_at,
        }
        for h in hits
    ]


def schema_hit_payload(
    ctx: RagContext, doc_hints: list[dict[str, str]], doc_plan: dict[str, object] | None
) -> dict[str, object]:
    """有 schema 提示时的召回产物(历史 SQL/口径/文档/技能/计划一次投影)。"""
    metric_hits = _metric_hit_dicts(ctx.metric_hits)
    out: dict[str, object] = {
        "schema_hint": ctx.schema_hint,
        "history_sql": ctx.history_sql,
        "relations_hint": ctx.relations_hint,
        "metric_hints": ctx.metric_hints,
        "metric_hits": metric_hits,
        "doc_hints": doc_hints,
        "skill_terms": ctx.skill_terms,
        "skill_examples": ctx.skill_examples,
        "skill_persona": ctx.skill_persona,
    }
    if doc_plan is not None:
        out["doc_plan"] = doc_plan
    if ctx.schema_graph is not None:
        out["schema_graph"] = ctx.schema_graph.to_dict()
    return out


# ── 节点2:schema 提示获取(RAG 召回优先,零命中/失败回退实时内省兜底)──
async def retrieve(state: AgentState) -> dict[str, object]:  # 召回/回退分支单点
    datasource_key = state.get("datasource_key", DEFAULT_DATASOURCE_KEY)
    # 召回问句:有历史才用消解后的改写问句(裸指代需要补全);单轮直接用
    # 原问——单轮改写会把地点/限定词改写掉,文档召回对齐原问才不丢锚点。
    # 入口 state 恒写入 question(缺键属编程错误),保留下标求值序
    question = effective_question(state)
    # 多轮继承:最近 3 条历史透传(api 侧取末条走继承路补上轮依赖表);
    # 单轮请求省略 history 键，保持请求体兼容。子查询自含,不带历史。
    ctx, doc_hints, doc_plan = await recall_doc_hints(
        tenant_key=state["tenant_key"],  # pyright: ignore[reportTypedDictNotRequiredAccess]
        datasource_key=datasource_key,
        question=question,
        history=list(state.get("history") or [])[-3:],
        # 调用者身份透传(入口 state 自 chat 请求写入;None=不携带键,
        # api 侧纯公共形态)
        user_id=state.get("user_id"),
        subqueries=list(state.get("doc_subqueries") or []),
    )
    if doc_plan is not None:
        emit_event(
            "trace",
            {
                "node": "retrieve",
                "fields": {
                    "kind": "doc_entity_link",
                    "clauses": doc_plan_clauses(doc_plan),
                    "rewritten": [
                        str(item)
                        for item in cast("list[object]", doc_plan.get("rewritten_queries") or [])
                    ],
                },
            },
        )
    # 历史 SQL 独立于表说明命中:「知识未抓取但 query_history 已有成功
    # 记录」的真实形态下,schema 空回退内省、history 照常作 few-shot,不整体丢弃。
    if ctx is not None and ctx.schema_hint.strip():
        return schema_hit_payload(ctx, doc_hints, doc_plan)
    # 召回服务不可用时，回退到实时表结构查询。
    meta = await deps.get_api().fetch_schema(
        tenant_key=state["tenant_key"],  # pyright: ignore[reportTypedDictNotRequiredAccess]
        datasource_key=datasource_key,
    )
    if meta is None:
        # 表结构不可用时返回空提示，但保留其他召回结果。
        out0: dict[str, object] = {
            "schema_hint": "",
            "history_sql": ctx.history_sql if ctx is not None else "",
        }
        if ctx is not None:
            out0["relations_hint"] = ctx.relations_hint
            out0["metric_hints"] = ctx.metric_hints
            out0["metric_hits"] = _metric_hit_dicts(ctx.metric_hits)
            out0["doc_hints"] = doc_hints
            out0["skill_terms"] = ctx.skill_terms
            out0["skill_examples"] = ctx.skill_examples
            out0["skill_persona"] = ctx.skill_persona
            if doc_plan is not None:
                out0["doc_plan"] = doc_plan
            if ctx.schema_graph is not None:
                out0["schema_graph"] = ctx.schema_graph.to_dict()
        return out0
    # 表级预筛(问题+术语/示例/指标共现加权打分,top-N)。零命中=空表
    # 集 → 既有哨兵形态(不新增终态);关闭开关(对拍/应急)= 全量注入逐字回退。
    settings = Settings()
    if settings.schema_prune:
        assets = "\n\n".join(
            x
            for x in (
                ctx.skill_terms if ctx is not None else "",
                ctx.skill_examples if ctx is not None else "",
                ctx.metric_hints if ctx is not None else "",
            )
            if x
        )
        original_count = len(meta.tables)
        meta, hits = prune_schema(question, meta, assets=assets, top_n=settings.schema_prune_top_n)
        emit_event(
            "trace",
            {
                "node": "retrieve",
                "fields": {
                    "kind": "table_prune",
                    "kept": [h.table for h in hits],
                    "cut_count": original_count - len(hits),
                    "scores": {h.table: h.score for h in hits},
                    "sources": {h.table: list(h.sources) for h in hits},
                },
            },
        )
    out: dict[str, object] = {
        "schema_hint": format_schema_hint(meta),
        "history_sql": ctx.history_sql if ctx is not None else "",
    }
    # 回退内省形态仍透传语义段(metric_hints 按问句命中,不受 schema
    # 命中约束;relations_hint 在召回空时本就为空)
    if ctx is not None:
        out["relations_hint"] = ctx.relations_hint
        out["metric_hints"] = ctx.metric_hints
        out["metric_hits"] = _metric_hit_dicts(ctx.metric_hits)
        out["doc_hints"] = doc_hints
        out["skill_terms"] = ctx.skill_terms
        out["skill_examples"] = ctx.skill_examples
        out["skill_persona"] = ctx.skill_persona
        if doc_plan is not None:
            out["doc_plan"] = doc_plan
    return out

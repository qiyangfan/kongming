"""ReAct 检查点恢复协议与图执行(从 main.py 按职责拆出,F1)。

承载「任务通道受限循环」的安全关键路径:在途确认判读、恢复提示复合校验、
Command(resume) 精确恢复与失配回退整步重跑;独立成模块降低审计成本
(未决动作被错兑=越权,恢复协议必须可单独走查)。
"""

import logging
from typing import Any, cast

# 执行器由 main.py 以 _run_react/_run_react_task 跨模块调用(非死代码)。
# pyright: reportUnusedFunction=false, reportPrivateUsage=false
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from kongming_agent.graph.checkpoints import (
    reset_checkpoint_context,
    set_checkpoint_context,
    thread_id_for_task,
)
from kongming_agent.graph.react import get_react_graph, react_recursion_limit
from kongming_agent.graph.react.result import suspended_or_final
from kongming_agent.llm import LlmError
from kongming_agent.query_contract import QueryReactIn, _initial_react_state

log = logging.getLogger(__name__)


def _interrupt_confirm_id(tup: object) -> str:
    """从检查点元组提取在途确认标识(恢复提示复合校验的安全闸):挂起写入行
    __interrupt__ 携带 interrupt 载荷。读不出/解析失败=空串——宁可重挂等待
    该确认自身的处置,不可把旧决策套到新在途确认上(未决动作被错兑=越权)。"""
    try:
        pending: Any = cast("Any", getattr(tup, "pending_writes", None)) or []
        for w in pending:
            if str(w[1]) != "__interrupt__":
                continue
            value: Any = w[2]
            # 反序列化恢复的挂起值为 Interrupt 元组(兼容裸 dict/单对象形态)
            for it in cast("list[Any]", value if isinstance(value, (list, tuple)) else [value]):
                payload = getattr(it, "value", it)
                d = cast("dict[str, Any]", payload) if isinstance(payload, dict) else None
                if d is not None:
                    cid = str(d.get("confirm_id") or "")
                    if cid:
                        return cid
    except Exception:
        log.warning("在途确认判读失败,恢复提示按失配处理", exc_info=True)
    return ""


def _match_resume(
    existing: object, resume_confirm: dict[str, object] | None
) -> dict[str, object] | None:
    """恢复提示复合校验(安全红线):confirm_id 须与快照在途确认一致才兑现。"""
    if resume_confirm is None:
        return None
    inflight_id = _interrupt_confirm_id(existing) if existing is not None else ""
    if inflight_id and str(resume_confirm.get("confirm_id") or "") == inflight_id:
        return {
            "decision": str(resume_confirm.get("decision") or ""),
            "confirm_id": inflight_id,
        }
    return None


async def _invoke_react(
    graph: Any,
    config: Any,
    req: QueryReactIn,
    has_thread: bool,
    effective_resume: dict[str, object] | None,
    thread_id: str,
) -> tuple[Any, str]:
    """按恢复形态调用图;恢复路径异常时如实回退整步重跑。"""
    try:
        if effective_resume is not None:
            return await graph.ainvoke(Command(resume=effective_resume), config=config), "snapshot"
        if has_thread:
            # 快照续跑(步骤内中断恢复);若快照停在确认点且无决策/决策失配,
            # confirm_gate 会再次挂起(同一确认行幂等复用)
            return await graph.ainvoke(None, config=config), "snapshot"
        return await graph.ainvoke(_initial_react_state(req), config=config), "fresh"
    except Exception:
        if effective_resume is None and not has_thread:
            raise
        # 恢复路径异常(线程态漂移/无挂起点可续):如实回退整步重跑,
        # 不向账本谎称恢复成功
        log.warning("检查点恢复失败,回退整步重跑: thread=%s", thread_id, exc_info=True)
        return await graph.ainvoke(_initial_react_state(req), config=config), "fresh"


async def _run_react_task(
    req: QueryReactIn,
    *,
    task_id: str,
    step_id: str,
    resume_confirm: dict[str, object] | None,
) -> dict[str, object]:
    """任务通道受限循环(检查点形态):线程确定性派生,
    推进点快照落控制面;已决确认经 Command(resume) 从挂起点精确恢复;
    线程既有快照(无确认挂起)时从中断处续跑(快照缺席回退整步重跑)。
    恢复方式随终态携带(fresh/snapshot),编排如实入步骤账,不谎称首次执行。"""
    graph = cast("Any", get_react_graph(checkpointed=True))
    thread_id = thread_id_for_task(task_id, step_id)
    set_checkpoint_context(
        tenant_key=req.tenant_key,
        task_id=task_id,
        step_id=step_id,
        trace_id=req.trace_id,
    )
    config = {
        "recursion_limit": react_recursion_limit(),
        "configurable": {"thread_id": thread_id},
    }
    try:
        has_thread = False
        existing: object = None
        if graph.checkpointer is not None:
            existing = await graph.checkpointer.aget_tuple(config)
            has_thread = existing is not None
        # 失配/无法判读一律视为无决策,走快照续跑:confirm_gate 原地重挂,
        # 同一确认行幂等复用,等待该确认自身的处置
        effective_resume = _match_resume(existing, resume_confirm)
        final, origin = await _invoke_react(
            graph, config, req, has_thread, effective_resume, thread_id
        )
    except GraphRecursionError:
        return {"error": "工具调用步数超限,请缩小问题范围后重试"}
    except LlmError:
        return {"llm_unavailable": True}
    finally:
        reset_checkpoint_context()
    return suspended_or_final(final, origin)


async def _run_react(req: QueryReactIn) -> dict[str, object]:
    """ReAct 图执行 + 故障收敛(与 _run_graph 同口径)。"""
    try:
        graph = get_react_graph()
        # langgraph 成员签名自带库侧 Unknown,访问点豁免;运行时即 dict(边界 cast)
        final = cast(
            "dict[str, object]",
            await graph.ainvoke(  # pyright: ignore[reportUnknownMemberType]
                _initial_react_state(req),
                config={"recursion_limit": react_recursion_limit()},
            ),
        )
    except GraphRecursionError:
        # 图步数兜底(不应触发:轮次上限先于 recursion_limit 收束)
        return {"error": "工具调用步数超限,请缩小问题范围后重试"}
    except LlmError:
        return {"llm_unavailable": True}
    return final

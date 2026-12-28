"""ReAct 终态判读单源:task_gen 步骤收口与 collab_wiring 成员回写共用。

verdict/执行证据/结论摘要/执行 SQL 四个观察口径此前分驻 task_gen 与
collab_wiring(键名兼容面 sql/generated_sql 三处耦合);归此单源后,
react 终态键变更只改此处。
"""

from __future__ import annotations

from typing import Any, cast


def react_verdict(final: dict[str, object]) -> str:
    """提取 ReAct 终态 verdict。测试替身可直接提供 verdict;真实调用从 execution 结果读取。"""
    v = final.get("verdict")
    if isinstance(v, str) and v:
        return v
    execution = final.get("execution")
    if isinstance(execution, dict):
        return str(cast("dict[str, object]", execution).get("verdict") or "")
    return str(getattr(execution, "verdict", "") or "")


def react_execution_evidence(final: dict[str, object]) -> bool:
    """工具执行证据判定(证据口径,单一定义):真实 react 终态的 execution
    载荷须带非空结果集(列或行)方构成完成证据——finalize 对纯文本直答会合成
    空结果集 PASS(graph/react/nodes 兜底),语言模型自述不算数。剧本化假体
    无 execution 键时不受此闸(verdict 即剧本结论)。"""
    execution = final.get("execution")
    if isinstance(execution, dict):
        execd = cast("dict[str, object]", execution)
        return bool(execd.get("columns") or execd.get("rows"))
    if execution is not None:
        result = cast("Any", execution)
        return bool(result.columns or result.rows)
    return True


def react_summary(final: dict[str, object]) -> str:
    """取结论摘要,缺失时回落到错误文案。"""
    return str(final.get("summary") or "") or str(final.get("error") or "")


def react_sql(final: dict[str, object]) -> str:
    """取执行 SQL(兼容 generated_sql 旧键)。"""
    return str(final.get("sql") or final.get("generated_sql") or "")

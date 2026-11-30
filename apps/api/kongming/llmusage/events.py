"""直连 LLM 非计费事件入队口径:所有 token 计量落库路径共用。

缺省关闭;仅 `via=direct`、`status=SUCCESS` 且本次实际新插入的记录入控制
outbox。失败调用只保留本地观测(事件不含 status,上报 0-token 失败只会污染
调用量);无 token 计量的辅助出站(如精排)不进入事件范围。
standalone/未装配控制面时静默跳过,不影响本地落库。
"""

from datetime import UTC, datetime
from typing import Any

from kongming.config import get_settings
from kongming.control.dependencies import control_runtime_optional
from kongming.control.usage import build_llm_usage_event


def enqueue_direct_llm_events(rows: list[dict[str, Any]], inserted_ids: set[str]) -> None:
    """为 via=direct 的首次落库行生成非计费 LLM 事件(非阻塞,不抛到调用方)。"""
    if not inserted_ids or not get_settings().control_llm_usage_report:
        return
    runtime = control_runtime_optional()
    reporter = runtime.usage if runtime is not None else None
    if reporter is None:  # standalone/未装配:无可达控制面,静默跳过
        return
    occurred_at = datetime.now(UTC)
    for row in rows:
        # 两条落库路径的键名不同:agent 上报用 id,bot 同步记录用 record_id
        event_id = row.get("id") or row.get("record_id")
        # 旧 agent 无 status 字段时落库按 SUCCESS,事件口径保持一致
        if row.get("via") != "direct" or row.get("status", "SUCCESS") != "SUCCESS":
            continue
        if not event_id or event_id not in inserted_ids:
            continue
        tenant_key = row.get("tenant_key")
        reporter.enqueue(
            build_llm_usage_event(
                event_id=str(event_id),
                occurred_at=occurred_at,
                tenant_id=str(row.get("tenant_id") or ""),
                tenant_key=str(tenant_key) if tenant_key else None,
                model=str(row["model"]),
                total_tokens=int(row.get("total_tokens") or 0),
            )
        )

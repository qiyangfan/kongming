"""会话前情摘要后台任务(add-session-context-summary D2)。

落库轮次终态后触发:水位后消息达阈值才调用 agent 生成/滚动更新摘要;
生成失败有界重试后保持旧摘要,不阻断主链路。数据库会话不跨越 LLM 调用,
写入以版本 CAS 收口(并发败者放弃,不双写)。
"""

import logging

from kongming.chat.agent_client import AgentClient
from kongming.chat.repository import SqlSessionSummaryStore
from kongming.config import get_settings
from kongming.db import get_sessionmaker

log = logging.getLogger(__name__)

_MAX_ROW_CHARS = 1000  # 单条消息进摘要素材的截断(问题/回答要点)
_MAX_SUMMARY_CHARS = 2000  # 摘要正文入库上限(约 500 token 量级)
_MAX_MESSAGES = 100  # 单次折叠窗口上限(agent 端入参同宽;超出留待下一触发点)


def estimate_tokens(text: str) -> int:
    """粗略 token 估算(中英混排按 4 字符≈1 token;阈值型判定足够)。"""
    return max(1, len(text) // 4)


def summary_messages(rows: list[dict[str, object]]) -> list[dict[str, str]]:
    """水位后消息 → 摘要素材:USER 问句与 ASSISTANT 回答要点;空文本跳过。"""
    out: list[dict[str, str]] = []
    for row in rows:
        role = str(row.get("role") or "")
        if role == "USER":
            text = str(row.get("question") or "").strip()
        elif role == "ASSISTANT":
            text = str(row.get("summary") or "").strip()
        else:
            continue
        if text:
            out.append({"role": role, "text": text[:_MAX_ROW_CHARS]})
    return out


def should_summarize(*, rows: list[dict[str, object]], min_messages: int, max_tokens: int) -> bool:
    """触发判定:未摘要消息条数达阈值,或素材估算 token 达阈值。"""
    if len(rows) >= min_messages:
        return True
    return estimate_tokens("\n".join(str(m["text"]) for m in summary_messages(rows))) >= max_tokens


async def summarize_session(
    session_id: str, trace_id: str, tenant_key: str, agent: AgentClient
) -> None:
    """生成/滚动更新会话摘要;全部异常收敛(后台任务语义)。"""
    try:
        settings = get_settings()
        # 段一:短会话读状态与水位后消息(块退出即释放连接)
        async with get_sessionmaker()() as s:
            store = SqlSessionSummaryStore(s)
            state = await store.get_state(session_id)
            if state is None:
                return
            rows = await store.messages_after(session_id, state.watermark)
        if not rows:
            return
        if not should_summarize(
            rows=rows,
            min_messages=settings.session_summary_min_messages,
            max_tokens=settings.session_summary_max_tokens,
        ):
            return
        window = rows[:_MAX_MESSAGES]
        messages = summary_messages(window)
        if not messages:
            return
        last_message_id = str(window[-1]["id"])

        # 段二:LLM 生成(池外等待;失败重试一次后保持旧值)
        summary: str | None = ""
        for attempt in (1, 2):
            summary = await agent.summarize_session(
                previous_summary=state.summary,
                messages=messages,
                trace_id=trace_id,
                tenant_key=tenant_key,
            )
            if summary:
                break
            log.warning("会话摘要生成失败(第 %d 次) session=%s", attempt, session_id)
        if not summary:
            return

        # 段三:版本 CAS 写(另开短会话;竞态落败仅日志)
        async with get_sessionmaker()() as s:
            store = SqlSessionSummaryStore(s)
            updated = await store.cas_update(
                session_id=session_id,
                seen_revision=state.revision,
                summary=summary[:_MAX_SUMMARY_CHARS],
                watermark=last_message_id,
            )
            await s.commit()
            if not updated:
                log.info("会话摘要并发落败(放弃本次结果) session=%s", session_id)
            else:
                log.info(
                    "会话摘要已更新 session=%s messages=%d chars=%d",
                    session_id,
                    len(messages),
                    len(summary[:_MAX_SUMMARY_CHARS]),
                )
    except Exception:  # 后台任务永不外抛(问答终态已返回)
        log.warning("会话摘要后台任务异常 session=%s", session_id, exc_info=True)

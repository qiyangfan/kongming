"""会话前情摘要内部端点(api 后台任务回调;ADR-002 内部令牌守门)。"""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from kongming_agent import deps
from kongming_agent.llm import LlmError
from kongming_agent.session_summary import build_summary_prompt, clean_summary

router = APIRouter(tags=["internal"])


class SummarizeMessageIn(BaseModel):
    """会话摘要素材单条消息(USER 问句 / ASSISTANT 回答要点)。"""

    role: Literal["USER", "ASSISTANT"]
    text: str = Field(min_length=1, max_length=4000)


class SummarizeSessionIn(BaseModel):
    """会话前情摘要请求(api 后台任务回调;用量归因到触发轮 trace)。"""

    previous_summary: str = Field(default="", max_length=4000)
    messages: list[SummarizeMessageIn] = Field(
        default_factory=list[SummarizeMessageIn], max_length=100
    )
    trace_id: str = Field(default="", max_length=64)
    tenant_key: str = Field(default="", max_length=64)


class SummarizeSessionOut(BaseModel):
    generated: bool  # False 时 api 保持旧摘要(不写库)
    summary: str = ""


@router.post("/internal/summarize-session", response_model=SummarizeSessionOut)
async def summarize_session_endpoint(req: SummarizeSessionIn) -> SummarizeSessionOut:
    """合并旧摘要与新增对话生成前情摘要;LLM 失败不抛 5xx(api 保持旧值)。"""
    system, user = build_summary_prompt(
        req.previous_summary,
        [{"role": m.role, "text": m.text} for m in req.messages],
    )
    try:
        raw = await deps.get_llm().chat(
            system,
            user,
            temperature=0.1,
            max_tokens=700,
            task="SUMMARIZE",
            trace_id=req.trace_id or None,
            tenant_key=req.tenant_key or None,
        )
    except LlmError:
        return SummarizeSessionOut(generated=False)
    summary = clean_summary(raw)
    return SummarizeSessionOut(generated=bool(summary), summary=summary)

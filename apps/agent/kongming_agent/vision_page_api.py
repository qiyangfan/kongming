"""agent 内部单页视觉抽取端点(api 文档导入 worker 调用;ADR-002)。"""

import base64
from typing import Any, Literal, cast

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from kongming_agent import deps
from kongming_agent.llm import LlmError
from kongming_agent.vision_page import (
    VisionBlock,
    VisionPageError,
    build_vision_page_prompt,
    parse_vision_page,
)

router = APIRouter(tags=["internal"])


class VisionPageIn(BaseModel):
    """单页请求:页号 + 图片 data;不携带文档/租户数据面凭证。"""

    model_config = ConfigDict(extra="forbid")

    page_no: int = Field(ge=1, le=5000)
    mime: Literal["image/png", "image/jpeg"]
    image_base64: str = Field(min_length=1, max_length=20_000_000)
    trace_id: str = Field(default="", max_length=64)
    tenant_key: str = Field(default="", max_length=64)


class VisionPageOut(BaseModel):
    """结构化单页输出;model 供 api 作业归因。"""

    page_no: int
    blocks: list[VisionBlock]
    confidence: float | None = None
    model: str = ""


@router.post("/internal/document/vision-page", response_model=VisionPageOut)
async def vision_page_endpoint(req: VisionPageIn) -> VisionPageOut:
    """调用 vision 路由抽取单页;未配置/畸形/超限全部失败关闭。"""
    llm = cast("Any", deps.get_llm())
    if not llm.has_route("vision"):
        raise HTTPException(status_code=503, detail="VISION_NOT_CONFIGURED")
    try:
        raw_bytes = base64.b64decode(req.image_base64, validate=True)
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=422, detail="INVALID_IMAGE") from e
    limit_mb = float(llm.image_limit_mb("vision"))
    if len(raw_bytes) > int(limit_mb * 1024 * 1024):
        raise HTTPException(status_code=413, detail="IMAGE_TOO_LARGE")
    system, user = build_vision_page_prompt(req.page_no)
    try:
        raw = await llm.chat_vision(
            system,
            user,
            images=[(req.mime, req.image_base64)],
            task="vision",
            trace_id=req.trace_id or None,
            tenant_key=req.tenant_key or None,
        )
    except LlmError as e:
        raise HTTPException(status_code=502, detail="VISION_UNAVAILABLE") from e
    try:
        page = parse_vision_page(raw, expected_page_no=req.page_no)
    except VisionPageError as e:
        raise HTTPException(status_code=422, detail=e.code) from e
    model = str(llm.routed_model("vision") or "")
    return VisionPageOut(
        page_no=page.page_no,
        blocks=page.blocks,
        confidence=page.confidence,
        model=model,
    )

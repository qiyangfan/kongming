"""单页视觉抽取的提示、结构契约与校验(不接数据库)。

模型只转写/抽取:页号必须等于请求页;表格保留行列;figure 只留 caption;
空块、空表格、跨页页号、超限结构一律失败,由调用方按页失败关闭。
"""

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

BlockType = Literal["title", "paragraph", "list", "table", "figure"]

VISION_PAGE_SYSTEM = (
    "你是文档页的视觉转写器。只转写图片中真实存在的文字和表格,不总结、"
    "不补全、不解释、不生成图片描述。输出严格 JSON:"
    '{"page_no":页号,"blocks":[{"type":"title|paragraph|list|table|figure",'
    '"text":"原文","rows":[["列1","列2"]],"caption":"表题或图题"}],'
    '"confidence":0到1或null}。表格必须是 rows 行列,不能拍平成一行;'
    "figure 只保留 caption,不写图片描述;块按阅读顺序排列;"
    "禁止跨页内容;page_no 必须等于请求页。不输出 JSON 以外的任何文字。"
)
VISION_PAGE_USER_TEMPLATE = "请转写第 {page_no} 页,只输出严格 JSON,page_no 必须为 {page_no}。"


class VisionPageError(Exception):
    """页输出不可用(报文畸形/结构非法/页号不符)。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class VisionBlock(BaseModel):
    """结构块:标题/段落/列表/表格/图;形状由类型约束。"""

    model_config = ConfigDict(extra="forbid")

    type: BlockType
    text: str = Field(default="", max_length=5000)
    rows: list[list[str]] = Field(default_factory=list[list[str]], max_length=200)
    caption: str = Field(default="", max_length=1000)

    def _check_table(self) -> None:
        if self.text.strip():
            raise ValueError("table 不允许把内容写进 text")
        if not self.rows:
            raise ValueError("table rows 为空")
        for row in self.rows:
            if not row or len(row) > 50:
                raise ValueError("table 行列数非法")
            if any(len(cell) > 2000 for cell in row):
                raise ValueError("table 单元格超长")

    def _check_figure(self) -> None:
        if self.text.strip():
            raise ValueError("figure 不允许可引用 text")
        if self.rows:
            raise ValueError("figure 不允许 rows")
        if not self.caption.strip():
            raise ValueError("figure caption 为空")

    def _check_text(self) -> None:
        if self.rows:
            raise ValueError("非 table 块不允许 rows")
        if self.caption.strip():
            raise ValueError("非 table/figure 块不允许 caption")
        if not self.text.strip():
            raise ValueError("文本块为空")

    @model_validator(mode="after")
    def _shape(self) -> "VisionBlock":
        if self.type == "table":
            self._check_table()
        elif self.type == "figure":
            self._check_figure()
        else:
            self._check_text()
        return self


class VisionPagePayload(BaseModel):
    """单页视觉输出(成功形态;空页/空块按失败处理)。"""

    model_config = ConfigDict(extra="forbid")

    page_no: int = Field(ge=1, le=5000)
    blocks: list[VisionBlock] = Field(min_length=1, max_length=200)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _limits(self) -> "VisionPagePayload":
        total = sum(
            len(block.text) + sum(len(cell) for row in block.rows for cell in row)
            for block in self.blocks
        )
        if total > 100_000:
            raise ValueError("页面文本超限")
        return self


def _strip_fence(raw: str) -> str:
    """剥离代码栅栏(容忍不完整栅栏)。"""
    body = raw.strip()
    if body.startswith("```"):
        body = re.sub(r"^```[a-zA-Z]*\n?", "", body)
        body = re.sub(r"\n?```$", "", body).strip()
    return body


def build_vision_page_prompt(page_no: int) -> tuple[str, str]:
    """返回 (system, user);页号只作为数据进入 user,不进 system 拼接。"""
    return VISION_PAGE_SYSTEM, VISION_PAGE_USER_TEMPLATE.format(page_no=page_no)


def parse_vision_page(raw: str, *, expected_page_no: int) -> VisionPagePayload:
    """严格解析模型输出:JSON/结构/page_no 任一不符即 VisionPageError。"""
    try:
        data = json.loads(_strip_fence(raw))
    except (ValueError, TypeError) as e:
        raise VisionPageError("INVALID_JSON") from e
    try:
        payload = VisionPagePayload.model_validate(data)
    except ValidationError as e:
        raise VisionPageError("SCHEMA_INVALID") from e
    if payload.page_no != expected_page_no:
        raise VisionPageError("PAGE_NO_MISMATCH")
    return payload

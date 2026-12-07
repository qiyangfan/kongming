"""文档上传入口的文件名校验与正文读取(同步上传与异步导入共用)。"""

import re

from fastapi import HTTPException, UploadFile

from kongming.config import get_settings
from kongming.rag.docparse import supported_extension


def doc_name_sensitive(name: str) -> bool:
    """上传文件名敏感信息检测(纯检测,不脱敏):复用护栏 pii_*/cred_ 规则
    的正则,命中即拒——文件名原样入库/回显/进 LLM 提示词,须在入口拦下;
    bankcard 规则既有 19/20 前缀排除(时间戳防误伤)对文件名同样生效。"""
    from kongming.guardrail.rules import REGISTRY

    for rule in REGISTRY:
        if (
            rule.guardrail_type == "input"
            and rule.name.startswith(("pii_", "cred_", "inj_"))
            # inj_ 一并拦:文件名经 source_ref 进召回文本→LLM 提示词,
            # 注入短语与 PII 同为入口防线
            and rule.pattern
            and re.search(rule.pattern, name)
        ):
            return True
    return False


async def read_doc_upload(file: UploadFile, *, max_bytes: int | None = None) -> tuple[str, bytes]:
    """校验文件名(非空/长度/敏感信息)并读取正文;返回 (文档名, 内容)。

    max_bytes 显式传入时覆盖旧上传分档上限(异步导入独立字节预算)。
    """
    settings = get_settings()
    ext = supported_extension(file.filename or "")
    if ext is None:
        raise HTTPException(status_code=400, detail="不支持的文件类型(md/txt/pdf/docx)") from None
    limit = (
        max_bytes
        if max_bytes is not None
        else (
            settings.rag_binary_upload_max_bytes
            if ext in (".pdf", ".docx")
            else settings.rag_text_upload_max_bytes
        )
    )
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(status_code=400, detail="文件超大小上限") from None
    doc_name = file.filename or "unnamed"
    if len(doc_name) > 150:
        raise HTTPException(status_code=400, detail="文件名过长(≤150)") from None
    if " §" in doc_name:
        # source_ref 以「 §」拼接章节,下游按该分隔符反解文档名;文档名自带会截断
        raise HTTPException(
            status_code=400, detail="文件名不能包含「 §」(与来源引用分隔符冲突),请重命名后上传"
        ) from None
    if doc_name_sensitive(doc_name):
        # 拒绝优于脱敏:脱敏后名可能撞文档唯一键(uq_documents_tdq)
        raise HTTPException(
            status_code=400, detail="文件名含敏感信息(手机号/证件号等),请重命名后上传"
        ) from None
    return doc_name, content

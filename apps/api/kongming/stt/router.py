"""stt 路由:POST /chat/stt——语音转文字进输入框。

权限复用 chat:execute(问数输入能力族,零新权限点);multipart 音频,
15MB 上限;即转即弃(不落盘不建附件行),操作审计仅记 action+size
(音频与转写正文不进日志)。引擎不可用 → 503 明示配方(
可选启用形态)。
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.auth.deps import CurrentUser, require_perm
from kongming.auth.repository import SqlOperLogRepo
from kongming.db import get_session
from kongming.stt.engine import FasterWhisperEngine
from kongming.stt.ports import EngineUnavailable
from kongming.stt.service import MAX_AUDIO_BYTES, AudioTooLarge, SttService

router = APIRouter(prefix="/chat", tags=["chat"])

_service: SttService | None = None


def get_stt_service() -> SttService:
    """组合根:引擎单例(懒加载,进程内首次请求时才加载模型)。"""
    global _service
    if _service is None:
        from kongming.config import get_settings

        _service = SttService(FasterWhisperEngine(get_settings().stt_model))
    return _service


@router.post(
    "/stt",
    dependencies=[Depends(require_perm("chat:execute"))],
)
async def transcribe_audio(
    file: Annotated[UploadFile, File(description="音频文件(webm/opus/mp3/wav/m4a)")],
    user: CurrentUser,
    svc: Annotated[SttService, Depends(get_stt_service)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """语音转文字:音频 → 文本(即转即弃;前端填入输入框确认后发送)。"""
    audio = await _read_audio_limited(file)
    await _audit_transcribe(user.user_id, size=len(audio))
    try:
        text = await svc.transcribe(audio)
    except AudioTooLarge as e:
        raise HTTPException(status_code=413, detail=str(e)) from None
    except EngineUnavailable as e:
        raise HTTPException(status_code=503, detail=f"STT_UNAVAILABLE: {e}") from None
    await session.commit()
    return {"text": text, "filename": file.filename or "audio", "request_id": str(uuid.uuid4())}


async def _read_audio_limited(file: UploadFile) -> bytes:
    """从 UploadFile 分块读并守住大小上限:multipart 场景 UploadFile 已消费
    原始流,request.stream() 会报 Stream consumed;SpooledTemporaryFile 超
    阈值已落盘,分块累计闸只控内存峰值(Content-Length 预检拒谎报体量)。"""
    declared = file.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail=f"音频超上限: {MAX_AUDIO_BYTES} 字节")
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail=f"音频超上限: {MAX_AUDIO_BYTES} 字节")
        chunks.append(chunk)
    return b"".join(chunks)


async def _audit_transcribe(user_id: str, *, size: int) -> None:
    """审计独立短会话:被拒/转写失败也要留痕——审计随业务事务提交
    会在失败路径被回滚吞掉(SessionOperLogSink 同款先例)。"""
    from kongming.db import get_sessionmaker

    async with get_sessionmaker()() as audit_session:
        await SqlOperLogRepo(audit_session).add(
            user_id,
            "chat.stt.transcribe",
            None,
            {"size": size},
        )
        await audit_session.commit()

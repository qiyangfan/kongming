"""文档实体抽取后台作业:worker 领取→覆盖式抽取→终态。

上传/导入只登记作业,不等待 LLM;QUEUED/RUNNING 未清空时检索图路径
停用(部分索引不做跨文档桥接)。抽取失败最多重试 MAX_ATTEMPTS 次,
超限落 FAILED 留因,不阻断文档本身可用。
"""

import logging

from kongming.config import get_settings
from kongming.db import get_sessionmaker
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.documents_service import DocNotFound, enrich_document
from kongming.rag.entity_extract import EntityExtractorPort, doc_entity_extractor_scope

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3  # 含首次领取;超限落 FAILED,避免坏文档长期占用 worker

# 本进程正在抽取的作业(陈旧回收据此排除:作业不心跳,长抽取可能超过回收阈值,
# 误回收会让同一文档被重领并发出第二次抽取)
_live_job_ids: set[str] = set()


def live_entity_job_ids() -> set[str]:
    """本进程在跑作业 id 快照(陈旧回收的排除集)。"""
    return set(_live_job_ids)


async def _run_extraction(
    repo: SqlDocumentRepo,
    extractor: EntityExtractorPort,
    *,
    tenant_id: str,
    doc_id: str,
    attempts: int,
) -> tuple[str, str, int]:
    """执行一次抽取并归类结果:("done"|"retry"|"failed", 原因, 实体行数)。"""
    try:
        n = await enrich_document(repo, extractor, tenant_id=tenant_id, doc_id=doc_id, strict=True)
    except DocNotFound:
        return ("failed", "DOC_NOT_FOUND", 0)
    except Exception as e:  # 任何抽取失败都收敛为作业终态
        retryable = getattr(e, "retryable", True)
        if not retryable or attempts >= MAX_ATTEMPTS:
            log.warning("文档实体抽取失败(不再重试,doc=%s)", doc_id, exc_info=True)
            return ("failed", f"{type(e).__name__}: {e}", 0)
        log.warning("文档实体抽取失败(回队重试,doc=%s)", doc_id, exc_info=True)
        return ("retry", f"{type(e).__name__}: {e}", 0)
    return ("done", "", n)


async def process_next_entity_job(extractor: EntityExtractorPort | None = None) -> bool:
    """领取并处理一个 QUEUED 作业;无作业或未配置抽取返回 False。

    extractor 注入仅供测试;生产按 KM_DOC_ENTITY_* 构造,并在本次处理后关闭其
    复用连接(抽取器实例级客户端)。"""
    if extractor is not None:
        return await _process_one(extractor)
    async with doc_entity_extractor_scope() as built:
        if built is None:
            return False
        return await _process_one(built)


async def _process_one(extractor: EntityExtractorPort) -> bool:
    """领取并处理一个 QUEUED 作业(抽取器由调用方给定)。"""
    settings = get_settings()
    async with get_sessionmaker()() as session:
        repo = SqlDocumentRepo(session, ts_config=settings.rag_fulltext_ts_config)
        job = await repo.claim_entity_job()
        if job is None:
            return False
        # 先固化 RUNNING:长抽取期间不占领取锁,进程中断由启动扫描回收
        await session.commit()
        doc_id = str(job["document_id"])
        tenant_id = str(job["tenant_id"])
        _live_job_ids.add(doc_id)
        try:
            outcome = await _run_extraction(
                repo,
                extractor,
                tenant_id=tenant_id,
                doc_id=doc_id,
                attempts=int(job["attempts"]),
            )
            # 终态写入前先回滚:抽取失败可能已让会话处于不可用状态,不回滚会写不进终态,
            # 作业就会永久卡在 RUNNING(该数据源图路径随之长期停用)
            try:
                await session.rollback()
                if outcome[0] == "done":
                    await repo.mark_entity_job_done(document_id=doc_id, entities=outcome[2])
                elif outcome[0] == "retry":
                    await repo.mark_entity_job_retry(document_id=doc_id, error=outcome[1])
                else:
                    await repo.mark_entity_job_failed(document_id=doc_id, error=outcome[1])
                await session.commit()
            except Exception:
                log.warning("实体作业终态写入失败(doc=%s,等陈旧回收)", doc_id, exc_info=True)
                await session.rollback()
        finally:
            _live_job_ids.discard(doc_id)
    return True

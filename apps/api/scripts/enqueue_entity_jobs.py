"""存量文档实体抽取作业登记:为尚无作业的文档幂等登记后台抽取作业。

新文档在上传/导入时自动登记;本脚本只补历史文档(伴表重建后为空,未登记
作业时实体索引就绪门禁不成立,图路径保持停用)。登记后由 API 进程内 worker
领取抽取;已达失败终态的文档不重排,需要时走管理端补抽入口。

按 (租户, 数据源) 分批登记并逐批提交:单条全表语句会在大库上集中锁与日志压力,
执行期间若有文档被硬删也会整批回滚。未配置抽取端点时拒跑——否则只会堆积
永远不会被领取的 QUEUED 行,让每个数据源的索引就绪门禁长期不成立。
"""

import asyncio

from sqlalchemy import text

from kongming.db import get_sessionmaker
from kongming.rag.entity_extract import build_doc_entity_extractor


async def main() -> None:
    if build_doc_entity_extractor() is None:
        raise SystemExit("未配置实体抽取端点(KM_DOC_ENTITY_*),拒绝登记作业")
    total = 0
    async with get_sessionmaker()() as session:
        scopes = (
            (
                await session.execute(
                    text(
                        "SELECT tenant_id, datasource_key FROM rag.documents"
                        " GROUP BY tenant_id, datasource_key ORDER BY tenant_id, datasource_key"
                    )
                )
            )
            .mappings()
            .all()
        )
        for scope in scopes:
            queued = (
                (
                    await session.execute(
                        text(
                            "INSERT INTO rag.document_entity_jobs"
                            " (document_id, tenant_id, datasource_key)"
                            " SELECT d.id, d.tenant_id, d.datasource_key FROM rag.documents d"
                            " WHERE d.tenant_id=:t AND d.datasource_key=:k"
                            "   AND NOT EXISTS ("
                            "     SELECT 1 FROM rag.document_entity_jobs j"
                            "     WHERE j.document_id = d.id"
                            "   )"
                            " ON CONFLICT (document_id) DO NOTHING"
                            " RETURNING document_id"
                        ),
                        {"t": scope["tenant_id"], "k": scope["datasource_key"]},
                    )
                )
                .scalars()
                .all()
            )
            await session.commit()
            total += len(queued)
            print(f"  {scope['datasource_key']}: {len(queued)}")
    print(f"entity jobs enqueued: {total}")


if __name__ == "__main__":
    asyncio.run(main())

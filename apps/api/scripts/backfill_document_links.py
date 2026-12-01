"""存量文档链接重建:扫描父块正文,覆盖写入 rag.document_links。

新文档在上传/导入时自动建链接;本脚本只补历史文档。按租户/数据源遍历,
幂等执行。
"""

import asyncio

from sqlalchemy import text

from kongming.db import get_sessionmaker
from kongming.rag.documents_repo import SqlDocumentRepo


async def main() -> None:
    async with get_sessionmaker()() as session:
        combos = (
            (
                await session.execute(
                    text(
                        "SELECT DISTINCT tenant_id, datasource_key FROM rag.documents"
                        " ORDER BY tenant_id, datasource_key"
                    )
                )
            )
            .mappings()
            .all()
        )
        repo = SqlDocumentRepo(session)
        total = 0
        for combo in combos:
            tenant_id = str(combo["tenant_id"])
            datasource_key = str(combo["datasource_key"])
            docs = await repo.list_documents(tenant_id=tenant_id, datasource_key=datasource_key)
            for doc in docs:
                await repo.rebuild_links_for_document(
                    tenant_id=tenant_id,
                    datasource_key=datasource_key,
                    document_id=str(doc["id"]),
                )
                total += 1
            await session.commit()
        print(f"document links rebuilt: {total}")


if __name__ == "__main__":
    asyncio.run(main())

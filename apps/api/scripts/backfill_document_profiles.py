"""存量文档画像回填:按租户/数据源重建 rag.document_profiles。

别名只来自文档名/标题,不依赖链接回填顺序;重复执行幂等(按文档覆盖写)。
"""

import asyncio

from sqlalchemy import text

from kongming.db import get_sessionmaker
from kongming.rag.agent_callback import get_agent_rag_client
from kongming.rag.documents_repo import SqlDocumentRepo
from kongming.rag.documents_service import build_document_profile_from_repo
from kongming.redis_client import get_redis


async def main() -> None:
    embedder = get_agent_rag_client(get_redis())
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
                await build_document_profile_from_repo(
                    repo,
                    embedder,
                    tenant_id=tenant_id,
                    datasource_key=datasource_key,
                    doc_id=str(doc["id"]),
                    doc_name=str(doc["doc_name"]),
                )
                total += 1
        print(f"document profiles rebuilt: {total}")


if __name__ == "__main__":
    asyncio.run(main())

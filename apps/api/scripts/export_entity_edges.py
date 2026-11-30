"""导出文档实体/共现边为 JSONL(未来图库只作派生读模型重建,不迁主数据)。

每行 provenance=租户/数据源/文档/父块/子块/实体;主键均为 UUID 文本。
按文档、父块序号、子块序号、规范化实体名稳定排序,便于增量导出与对账。
用法:uv run python scripts/export_entity_edges.py --tenant-key default \
  --datasource-key default --limit 10000 --offset 0
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence

from sqlalchemy import text

from kongming.db import get_sessionmaker

_SQL = """
SELECT
    e.tenant_id::text AS tenant_id,
    e.datasource_key AS datasource_key,
    e.document_id::text AS document_id,
    d.doc_name AS document_name,
    p.id::text AS parent_id,
    p.seq AS parent_seq,
    p.source_ref AS parent_source_ref,
    c.id::text AS child_id,
    c.seq AS child_seq,
    c.source_ref AS child_source_ref,
    e.name AS entity_name,
    e.name_normalized AS entity_name_normalized
FROM rag.document_chunk_entities e
JOIN rag.documents d ON d.id = e.document_id
JOIN rag.document_chunks c ON c.id = e.chunk_id
JOIN rag.document_chunks p ON p.id = c.parent_id
WHERE e.tenant_id = :t AND e.datasource_key = :d
ORDER BY e.document_id, p.seq, c.seq, e.name_normalized
LIMIT :limit OFFSET :offset
"""


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """命令行参数(导出范围与分页;不接收凭证)。"""
    parser = argparse.ArgumentParser(description="导出文档实体/边 JSONL")
    parser.add_argument("--tenant-key", default="default")
    parser.add_argument("--datasource-key", default="default")
    parser.add_argument("--limit", type=int, default=10000)
    parser.add_argument("--offset", type=int, default=0)
    return parser.parse_args(argv)


async def _export(*, tenant_key: str, datasource_key: str, limit: int, offset: int) -> int:
    """按租户键解析内部 UUID 并逐行输出;租户不存在返回非零。"""
    if limit <= 0 or offset < 0:
        print("limit 必须 >0 且 offset >=0", file=sys.stderr)
        return 2
    async with get_sessionmaker()() as session:
        tenant_id = (
            await session.execute(
                text("SELECT id FROM public.sys_tenant WHERE tenant_key=:k"),
                {"k": tenant_key},
            )
        ).scalar_one_or_none()
        if tenant_id is None:
            print(f"租户不存在: {tenant_key}", file=sys.stderr)
            return 2
        rows = (
            (
                await session.execute(
                    text(_SQL),
                    {
                        "t": tenant_id,
                        "d": datasource_key,
                        "limit": limit,
                        "offset": offset,
                    },
                )
            )
            .mappings()
            .all()
        )
    for row in rows:
        print(json.dumps(dict(row), ensure_ascii=False, default=str))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    return asyncio.run(
        _export(
            tenant_key=args.tenant_key,
            datasource_key=args.datasource_key,
            limit=args.limit,
            offset=args.offset,
        )
    )


if __name__ == "__main__":
    sys.exit(main())

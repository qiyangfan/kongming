"""外键内省共享查询:default 会话与动态数据源只读连接同一条 SQL。"""

from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession


async def fetch_fk_pairs(
    conn: AsyncSession | AsyncConnection, *, schemas: list[str]
) -> list[dict[str, Any]]:
    """按 schema 集读取外键列对;复合键按 `pg_constraint` 列数组顺序配对。"""
    # 外键名只在表内唯一,用关系 OID 配对可避免不同表的同名约束串在一起。
    rows = (
        (
            await conn.execute(
                text(
                    "SELECT source_ns.nspname AS table_schema, source.relname AS table_name,"
                    "       source_att.attname AS column_name,"
                    "       target_ns.nspname AS f_schema, target.relname AS f_table,"
                    "       target_att.attname AS f_col, fk.conname AS constraint_name,"
                    "       key_pair.ordinality AS ordinal_position"
                    " FROM pg_constraint fk"
                    " JOIN pg_class source ON source.oid=fk.conrelid"
                    " JOIN pg_namespace source_ns ON source_ns.oid=source.relnamespace"
                    " JOIN pg_class target ON target.oid=fk.confrelid"
                    " JOIN pg_namespace target_ns ON target_ns.oid=target.relnamespace"
                    " JOIN LATERAL unnest(fk.conkey, fk.confkey) WITH ORDINALITY"
                    " AS key_pair(source_attnum, target_attnum, ordinality) ON TRUE"
                    " JOIN pg_attribute source_att ON source_att.attrelid=source.oid"
                    "  AND source_att.attnum=key_pair.source_attnum"
                    " JOIN pg_attribute target_att ON target_att.attrelid=target.oid"
                    "  AND target_att.attnum=key_pair.target_attnum"
                    " WHERE fk.contype='f'"
                    "   AND source_ns.nspname = ANY(CAST(:ss AS text[]))"
                    " ORDER BY source_ns.nspname, source.relname, fk.conname, key_pair.ordinality"
                ),
                {"ss": schemas},
            )
        )
        .mappings()
        .all()
    )
    return [
        {
            "source_table": f"{r['table_schema']}.{r['table_name']}",
            "target_table": f"{r['f_schema']}.{r['f_table']}",
            "left_col": str(r["column_name"]),
            "right_col": str(r["f_col"]),
            "constraint_name": str(r["constraint_name"]),
            "ordinal": int(cast("int", r["ordinal_position"])),
        }
        for r in rows
    ]


class ConnectionFkIntrospector:
    """FkIntrospector 连接绑定实现(默认会话/动态只读连接共用)。"""

    def __init__(
        self,
        conn: AsyncSession | AsyncConnection,
        *,
        schemas: list[str],
    ) -> None:
        self._conn = conn
        self._schemas = schemas

    async def fetch_fk_pairs(self, *, schemas: list[str]) -> list[dict[str, Any]]:
        # 端口参数保留语义,但绑定 schema 集优先:调用方不得越出数据域
        del schemas
        return await fetch_fk_pairs(self._conn, schemas=self._schemas)

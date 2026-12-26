"""documents_repo 拆分后的公共基座:会话持用、错误翻译与读 SQL 执行。

SqlDocumentRepo 组合门面(见 documents_repo.py)持有本基座,四个职责组件
(documents_repo_store / _query / _entities / _jobs)继承它以共享 `_s`、
`_ts` 与 `_read`;SQL、常量与写路径分属各组件文件。"""

from typing import Any

from sqlalchemy import text as text  # 组件文件经 `from ...common import text` 复用
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import TextClause

from kongming.config import DEFAULT_FULLTEXT_TS_CONFIG, validated_fulltext_ts_config
from kongming.rag.ports import DocumentStoreError


class DocumentRepoBase:
    """仓储组件公共基座:仅持会话与全文配置,不做任何业务。"""

    def __init__(self, s: AsyncSession, ts_config: str = DEFAULT_FULLTEXT_TS_CONFIG) -> None:
        self._s = s
        # 全文分词配置:白名单校验 fail-fast,组合根注入部署值(缺省 simple)。
        # 文档写入与检索共用同一注入值——同库不允许两种分词形态并存
        self._ts = validated_fulltext_ts_config(ts_config)

    async def commit(self) -> None:
        await self._s.commit()

    async def rollback(self) -> None:
        await self._s.rollback()

    async def _read(self, stmt: TextClause, params: Any = None) -> Any:
        """执行读 SQL;连接/查询层错误翻译为端口异常,用例层按已知降级域捕获。"""
        try:
            return await self._s.execute(stmt, params)
        except SQLAlchemyError as e:
            raise DocumentStoreError from e

"""document-rag 仓储·实体作业状态机:排队/认领/重试/恢复。"""

from collections.abc import Collection
from typing import Any

from sqlalchemy import text

from kongming.rag import documents_repo_constants  # 退避基数走模块属性访问,供测试 patch
from kongming.rag.documents_repo_common import DocumentRepoBase
from kongming.rag.documents_repo_constants import (
    JOB_DONE,
    JOB_FAILED,
    JOB_QUEUED,
    JOB_RUNNING,
)


class DocumentJobRepo(DocumentRepoBase):  # pylint: disable=too-many-public-methods  # 实体作业状态机仓储
    async def has_pending_entity_jobs(self, *, tenant_id: str, datasource_key: str) -> bool:
        """该数据源是否有排队或执行中的抽取作业(索引仍在构建的判据)。"""
        value = (
            await self._read(
                text(
                    f"SELECT EXISTS ("  # noqa: S608  # {JOB_*} 为模块级状态常量
                    " SELECT 1 FROM rag.document_entity_jobs"
                    " WHERE tenant_id=:t AND datasource_key=:d"
                    f"   AND status IN ('{JOB_QUEUED}','{JOB_RUNNING}')"
                    ")"
                ),
                {"t": tenant_id, "d": datasource_key},
            )
        ).scalar_one()
        return bool(value)

    async def enqueue_entity_job(
        self, *, tenant_id: str, datasource_key: str, document_id: str
    ) -> None:
        """在保存点内登记或重置文档抽取作业(与文档写入同事务,失败不毁主写入)。

        覆盖式写入会换新 document_id,冲突分支实际不可达;保留它只为防御
        「对同一 document_id 重登记」,且不会把 RUNNING 作业打回 QUEUED。
        作业行随文档级联删除。调用方负责 commit。"""
        async with self._s.begin_nested():
            await self._s.execute(
                text(
                    f"INSERT INTO rag.document_entity_jobs"  # noqa: S608  # {JOB_*} 为模块级状态常量
                    " (document_id, tenant_id, datasource_key)"
                    " VALUES (:d, :t, :k)"
                    " ON CONFLICT (document_id) DO UPDATE SET"
                    f"  status='{JOB_QUEUED}', attempts=0, entities=0, error=NULL,"
                    "  updated_at=now(), finished_at=NULL"
                    # 覆盖式写入后 document_id 必变,冲突分支仅为防御:不得把正在跑的
                    # 作业打回 QUEUED(会造成重复抽取并绕过重试上限)
                    f" WHERE rag.document_entity_jobs.status <> '{JOB_RUNNING}'"
                ),
                {"d": document_id, "t": tenant_id, "k": datasource_key},
            )

    async def ensure_entity_job(
        self, *, tenant_id: str, datasource_key: str, document_id: str
    ) -> None:
        """幂等补登记:仅当该数据源整体还没有实体行、且本文档无作业行时登记。

        用于幂等跳过的重复上传/导入:抽取端点晚于首次入库开启时,这些文档此前
        不会留下作业行、永远不会被后台抽取。数据源已有实体行时一律不补——那说明
        抽取已跑过,无实体行只代表「抽过但没抽到」,重排会白费出站,还会让该数据源
        的图路径在排队期间停用(部分索引的存量文档走回填脚本)。调用方负责 commit。"""
        async with self._s.begin_nested():
            await self._s.execute(
                text(
                    # 参数同时出现在 SELECT 列表与子查询 WHERE 里,不加显式转换
                    # PostgreSQL 会推断出不一致类型(inconsistent types deduced)
                    "INSERT INTO rag.document_entity_jobs"
                    " (document_id, tenant_id, datasource_key)"
                    " SELECT CAST(:d AS uuid), CAST(:t AS uuid), CAST(:k AS varchar)"
                    " WHERE NOT EXISTS ("
                    "  SELECT 1 FROM rag.document_chunk_entities"
                    "  WHERE tenant_id = CAST(:t AS uuid)"
                    "    AND datasource_key = CAST(:k AS varchar)"
                    " )"
                    " ON CONFLICT (document_id) DO NOTHING"
                ),
                {"d": document_id, "t": tenant_id, "k": datasource_key},
            )

    async def clear_entity_job(self, *, document_id: str) -> None:
        """删除未在执行的抽取作业(手动补抽后避免 worker 重复出站)。"""
        await self._s.execute(
            text(
                f"DELETE FROM rag.document_entity_jobs"  # noqa: S608  # {JOB_*} 为模块级状态常量
                f" WHERE document_id=:d AND status <> '{JOB_RUNNING}'"
            ),
            {"d": document_id},
        )

    async def claim_entity_job(self) -> dict[str, Any] | None:
        """领取最早 QUEUED 作业并置 RUNNING(SKIP LOCKED 支持多 worker)。

        退避基数每次调用时从 constants 模块属性现读:测试 monkeypatch
        该模块属性,绑定 import 会在 import 时固化数值绕过 patch。"""
        backoff = documents_repo_constants.ENTITY_RETRY_BACKOFF_SECONDS
        row = (
            (
                await self._s.execute(
                    text(
                        f"WITH next AS ("  # noqa: S608  # {JOB_*} 为模块级状态常量
                        " SELECT document_id FROM rag.document_entity_jobs"
                        f" WHERE status='{JOB_QUEUED}'"
                        "   AND (attempts = 0 OR updated_at <="
                        "        now() - (attempts * :backoff) * interval '1 second')"
                        " ORDER BY created_at"
                        " FOR UPDATE SKIP LOCKED LIMIT 1"
                        ")"
                        " UPDATE rag.document_entity_jobs j"
                        f" SET status='{JOB_RUNNING}', attempts=j.attempts+1, updated_at=now()"
                        " FROM next WHERE j.document_id=next.document_id"
                        " RETURNING j.document_id, j.tenant_id, j.datasource_key, j.attempts"
                    ),
                    {"backoff": backoff},
                )
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row is not None else None

    async def mark_entity_job_done(self, *, document_id: str, entities: int) -> None:
        """作业成功终态(实体行数入账;调用方负责 commit)。

        只改 RUNNING:作业被陈旧回收并被他人重领后,原 worker 的终态不得覆盖
        新一轮执行(否则 RUNNING 被写成 DONE/QUEUED,重试上限与状态机都被绕过)。"""
        await self._s.execute(
            text(
                f"UPDATE rag.document_entity_jobs"  # noqa: S608  # {JOB_*} 为模块级状态常量
                f" SET status='{JOB_DONE}', entities=:n, error=NULL,"
                "     updated_at=now(), finished_at=now()"
                f" WHERE document_id=:d AND status='{JOB_RUNNING}'"
            ),
            {"d": document_id, "n": entities},
        )

    async def mark_entity_job_retry(self, *, document_id: str, error: str) -> None:
        """可重试失败回 QUEUED;重试上限由调用方按 attempts 判定(仅改 RUNNING)。"""
        await self._s.execute(
            text(
                f"UPDATE rag.document_entity_jobs"  # noqa: S608  # {JOB_*} 为模块级状态常量
                f" SET status='{JOB_QUEUED}', error=:e, updated_at=now()"
                f" WHERE document_id=:d AND status='{JOB_RUNNING}'"
            ),
            {"d": document_id, "e": error[:200]},
        )

    async def mark_entity_job_failed(self, *, document_id: str, error: str) -> None:
        """不可重试或超过重试上限的失败终态(仅改 RUNNING)。"""
        await self._s.execute(
            text(
                f"UPDATE rag.document_entity_jobs"  # noqa: S608  # {JOB_*} 为模块级状态常量
                f" SET status='{JOB_FAILED}', error=:e,"
                "     updated_at=now(), finished_at=now()"
                f" WHERE document_id=:d AND status='{JOB_RUNNING}'"
            ),
            {"d": document_id, "e": error[:200]},
        )

    async def recover_running_entity_jobs(self) -> int:
        """启动扫描:上个进程中断的 RUNNING 作业回到 QUEUED(调用方 commit)。"""
        result = await self._s.execute(
            text(
                f"UPDATE rag.document_entity_jobs"  # noqa: S608  # {JOB_*} 为模块级状态常量
                f" SET status='{JOB_QUEUED}', attempts=greatest(attempts - 1, 0), updated_at=now()"
                f" WHERE status='{JOB_RUNNING}'"
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def reclaim_stale_entity_jobs(
        self, *, stale_minutes: int, live_ids: Collection[str] = ()
    ) -> int:
        """回收长时间停在 RUNNING 的作业(进程内任务被取消/连接失效等)。

        作业不心跳,故阈值取保守值:正常抽取远小于此,超过即可判定为无人认领。
        live_ids 是本进程正在抽取的作业:长抽取可能超过阈值,把它们排除在外,
        否则同一文档会被重领并发出第二次抽取(重复计费 + 覆盖式写并发)。
        回收时回退一次 attempts(领取已 +1 但并未真正失败)。"""
        result = await self._s.execute(
            text(
                f"UPDATE rag.document_entity_jobs"  # noqa: S608  # {JOB_*} 为模块级状态常量
                f" SET status='{JOB_QUEUED}', attempts=greatest(attempts - 1, 0),"
                "     updated_at=now(), error='stale_running_reclaimed'"
                f" WHERE status='{JOB_RUNNING}'"
                "   AND updated_at < now() - (:m * interval '1 minute')"
                "   AND NOT (document_id = ANY(:live))"
            ),
            {"m": stale_minutes, "live": list(live_ids)},
        )
        return int(getattr(result, "rowcount", 0) or 0)

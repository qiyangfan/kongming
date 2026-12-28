"""文档异步导入:作业状态仓储、源文件存储与成功结果原子落库。

状态机(QUEUED→RUNNING→SUCCEEDED/FAILED/CANCELLED;RUNNING 启动收敛
INTERRUPTED)只在本模块收口。源文件路径由 tenant/job UUID 派生,不接受
用户文件名拼接;页/块/文档在同一事务成功后才替换旧文档。
"""

import asyncio
import contextlib
import uuid
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.db import uuid7

if TYPE_CHECKING:
    from kongming.rag.documents_repo import SqlDocumentRepo

QUEUED = "QUEUED"
RUNNING = "RUNNING"
SUCCEEDED = "SUCCEEDED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"
PARSER_PROFILES = frozenset({"auto", "visual"})
PAGE_PARSER_VERSION = "page-v1"


class ImportConflict(Exception):
    """同一租户/数据源/文档已有活动导入(部分唯一索引冲突)。"""


class ImportStateError(Exception):
    """作业不存在、不属于调用者或状态迁移不允许。"""


# 协议聚合面:导入域读写+源文件管理端口在此汇总,方法数=领域面清点
# pylint: disable=too-many-public-methods
class DocumentImportRepo:
    """作业表 SQL 仓储(tenant/datasource 过滤在读写两端都校验)。"""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def rollback(self) -> None:
        """结束当前读事务(长出站前调用,避免整段占住池连接)。"""
        await self._s.rollback()

    async def create_job(
        self,
        *,
        tenant_id: str,
        datasource_key: str,
        doc_name: str,
        content_hash: str,
        mime: str,
        size_bytes: int,
        source_path: str,
        parser_profile: str,
        created_by: str,
    ) -> dict[str, Any]:
        """创建 QUEUED 作业;活动作业唯一索引冲突映射 ImportConflict。"""
        if parser_profile not in PARSER_PROFILES:
            raise ValueError(f"parser_profile 非法: {parser_profile}")
        try:
            row = (
                (
                    await self._s.execute(
                        text(
                            f"INSERT INTO rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                            " (id, tenant_id, datasource_key, doc_name, content_hash,"
                            "  mime, size_bytes, source_path, status, parser_profile,"
                            "  created_by)"
                            f" VALUES (:i, :t, :d, :n, :h, :m, :s, :p, '{QUEUED}',"
                            "         :profile, :u)"
                            " RETURNING *"
                        ),
                        {
                            "i": str(uuid7()),
                            "t": tenant_id,
                            "d": datasource_key,
                            "n": doc_name,
                            "h": content_hash,
                            "m": mime,
                            "s": size_bytes,
                            "p": source_path,
                            "profile": parser_profile,
                            "u": created_by,
                        },
                    )
                )
                .mappings()
                .one()
            )
            await self._s.commit()
        except IntegrityError as e:
            await self._s.rollback()
            raise ImportConflict(doc_name) from e
        return dict(row)

    async def get_job(
        self, *, tenant_id: str, datasource_key: str, job_id: str
    ) -> dict[str, Any] | None:
        """按调用者租户/数据源读取作业;越界同形 None。"""
        row = (
            (
                await self._s.execute(
                    text(
                        "SELECT * FROM rag.document_import_jobs"
                        " WHERE id=:i AND tenant_id=:t AND datasource_key=:d"
                    ),
                    {"i": job_id, "t": tenant_id, "d": datasource_key},
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else dict(row)

    async def claim_job(self, job_id: str) -> dict[str, Any] | None:
        """后台任务领取指定 QUEUED 作业;源文件路径未就绪不可领取。"""
        row = (
            (
                await self._s.execute(
                    text(
                        f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                        f" SET status='{RUNNING}', attempt=attempt+1, updated_at=now()"
                        f" WHERE id=:i AND status='{QUEUED}' AND source_path <> ''"
                        " RETURNING *"
                    ),
                    {"i": job_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        await self._s.commit()
        return None if row is None else dict(row)

    async def list_jobs(
        self, *, tenant_id: str, datasource_key: str, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        """按创建倒序列出调用者可见作业。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT * FROM rag.document_import_jobs"
                        " WHERE tenant_id=:t AND datasource_key=:d"
                        " ORDER BY created_at DESC, id DESC LIMIT :l OFFSET :o"
                    ),
                    {"t": tenant_id, "d": datasource_key, "l": limit, "o": offset},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def claim_next(self) -> dict[str, Any] | None:
        """worker 领取最早可执行 QUEUED 作业;源文件未就绪不领取。"""
        row = (
            (
                await self._s.execute(
                    text(
                        f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                        f" SET status='{RUNNING}', attempt=attempt+1, updated_at=now()"
                        " WHERE id = ("
                        "   SELECT id FROM rag.document_import_jobs"
                        f"   WHERE status='{QUEUED}' AND source_path <> ''"
                        "   ORDER BY created_at, id"
                        "   FOR UPDATE SKIP LOCKED LIMIT 1"
                        " )"
                        " RETURNING *"
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        await self._s.commit()
        return None if row is None else dict(row)

    async def set_vision_metadata(
        self,
        *,
        job_id: str,
        provider: str,
        model: str,
        parser_version: str,
        commit: bool = True,
    ) -> None:
        """记录实际 vision provider/model/解析版本(失败归因与重跑依据)。"""
        await self._s.execute(
            text(
                "UPDATE rag.document_import_jobs"
                " SET provider=:provider, model=:model, parser_version=:version,"
                "     updated_at=now()"
                " WHERE id=:i"
            ),
            {
                "i": job_id,
                "provider": provider[:64],
                "model": model[:128],
                "version": parser_version[:64],
            },
        )
        if commit:
            await self._s.commit()

    async def set_source_path(self, *, job_id: str, source_path: str) -> None:
        """源文件落盘后登记相对路径(创建作业时路径尚未生成)。"""
        await self._s.execute(
            text(
                "UPDATE rag.document_import_jobs SET source_path=:p, updated_at=now() WHERE id=:i"
            ),
            {"i": job_id, "p": source_path},
        )
        await self._s.commit()

    async def update_progress(self, *, job_id: str, pages_total: int, pages_done: int) -> bool:
        """RUNNING 作业更新页进度;非 RUNNING/不存在返回 False。"""
        hit = (
            await self._s.execute(
                text(
                    f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                    " SET pages_total=:total, pages_done=:done, updated_at=now()"
                    f" WHERE id=:i AND status='{RUNNING}'"
                    " RETURNING id"
                ),
                {"i": job_id, "total": pages_total, "done": pages_done},
            )
        ).scalar_one_or_none()
        await self._s.commit()
        return hit is not None

    async def mark_succeeded(self, *, job_id: str, document_id: str, commit: bool = True) -> bool:
        """RUNNING→SUCCEEDED;document_id 指向本次原子替换后的文档。"""
        hit = (
            await self._s.execute(
                text(
                    f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                    f" SET status='{SUCCEEDED}', document_id=:doc, finished_at=now(),"
                    "     error_code=NULL, error_message=NULL, updated_at=now()"
                    f" WHERE id=:i AND status='{RUNNING}'"
                    " RETURNING id"
                ),
                {"i": job_id, "doc": document_id},
            )
        ).scalar_one_or_none()
        if commit:
            await self._s.commit()
        return hit is not None

    async def mark_failed(self, *, job_id: str, error_code: str, error_message: str) -> bool:
        """QUEUED/RUNNING→FAILED;错误列保留可诊断信息(不写原文/页图)。"""
        hit = (
            await self._s.execute(
                text(
                    f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                    f" SET status='{FAILED}', error_code=:c, error_message=:m,"
                    "     finished_at=now(), updated_at=now()"
                    f" WHERE id=:i AND status IN ('{QUEUED}','{RUNNING}')"
                    " RETURNING id"
                ),
                {"i": job_id, "c": error_code[:64], "m": error_message[:2000]},
            )
        ).scalar_one_or_none()
        await self._s.commit()
        return hit is not None

    async def cancel_active_for_datasource(self, *, tenant_id: str, datasource_key: str) -> int:
        """数据源删除级联:该范围活动作业(QUEUED/RUNNING)收敛取消。

        错误码标记删除原因(审计可辨「人工取消」与「随源删除」);
        作业行保留供审计与源文件保留期清理;同会话执行,事务随调用方。"""
        hit = (
            await self._s.execute(
                text(
                    f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                    f" SET status='{CANCELLED}', error_code='DATASOURCE_DELETED',"
                    "     error_message='数据源已删除', finished_at=now(), updated_at=now()"
                    " WHERE tenant_id=:t AND datasource_key=:d"
                    f"   AND status IN ('{QUEUED}','{RUNNING}')"
                    " RETURNING id"
                ),
                {"t": tenant_id, "d": datasource_key},
            )
        ).all()
        return len(hit)

    async def cancel(self, *, tenant_id: str, datasource_key: str, job_id: str) -> bool:
        """调用者取消 QUEUED/RUNNING 作业;终态/越界返回 False。"""
        hit = (
            await self._s.execute(
                text(
                    f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                    f" SET status='{CANCELLED}', finished_at=now(), updated_at=now()"
                    " WHERE id=:i AND tenant_id=:t AND datasource_key=:d"
                    f"   AND status IN ('{QUEUED}','{RUNNING}')"
                    " RETURNING id"
                ),
                {"i": job_id, "t": tenant_id, "d": datasource_key},
            )
        ).scalar_one_or_none()
        await self._s.commit()
        return hit is not None

    async def recover_running(self) -> int:
        """启动把遗留 RUNNING 收敛为 FAILED/INTERRUPTED(单节点前提)。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                        f" SET status='{FAILED}', error_code='INTERRUPTED',"
                        "     error_message='进程重启中断,可重试', finished_at=now(),"
                        "     updated_at=now()"
                        f" WHERE status='{RUNNING}'"
                        " RETURNING id"
                    )
                )
            )
            .scalars()
            .all()
        )
        await self._s.commit()
        return len(rows)

    async def reclaim_stale_running(
        self, *, stale_minutes: int, live_ids: Collection[str] = ()
    ) -> list[str]:
        """回收长时间无进展的 RUNNING 作业,返回被回收的作业 id。

        导入按页刷新 updated_at,超过阈值即判定无人认领(worker 任务被取消或异常
        退出后,行会一直停在 RUNNING 直到下次重启,并占住同名活动作业唯一索引)。
        调用方传入进程内仍在处理的作业 id 排除,避免误杀长时间 embedding 的正常作业。
        """
        rows = (
            (
                await self._s.execute(
                    text(
                        f"SELECT id FROM rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                        f" WHERE status='{RUNNING}'"
                        "   AND updated_at < now() - (:m * interval '1 minute')"
                    ),
                    {"m": stale_minutes},
                )
            )
            .scalars()
            .all()
        )
        live = {str(job_id) for job_id in live_ids}
        targets = [row for row in rows if str(row) not in live]
        if not targets:
            return []
        reclaimed = (
            (
                await self._s.execute(
                    text(
                        f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                        f" SET status='{FAILED}', error_code='INTERRUPTED',"
                        "     error_message='长时间无进展,已回收,可重试',"
                        "     finished_at=now(), updated_at=now()"
                        f" WHERE status='{RUNNING}' AND id = ANY(:ids)"
                        " RETURNING id"
                    ),
                    {"ids": targets},
                )
            )
            .scalars()
            .all()
        )
        await self._s.commit()
        return [str(job_id) for job_id in reclaimed]

    async def fail_queued_without_source(self, *, older_than_sec: int = 0) -> int:
        """收敛源文件路径未写入的 QUEUED 作业;older_than_sec=0 表示启动全量清理。"""
        rows = (
            (
                await self._s.execute(
                    text(
                        f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                        f" SET status='{FAILED}', error_code='SOURCE_MISSING',"
                        "     error_message='源文件未落盘', finished_at=now(), updated_at=now()"
                        f" WHERE status='{QUEUED}' AND source_path=''"
                        "   AND created_at < now() - make_interval(secs => :older)"
                        " RETURNING id"
                    ),
                    {"older": older_than_sec},
                )
            )
            .scalars()
            .all()
        )
        await self._s.commit()
        return len(rows)

    async def status(self, job_id: str) -> str | None:
        """worker 内部取消/终态检查(不做租户过滤,不对外暴露)。"""
        return (
            await self._s.execute(
                text("SELECT status FROM rag.document_import_jobs WHERE id=:i"),
                {"i": job_id},
            )
        ).scalar_one_or_none()

    async def pages_used_today(self, *, tenant_id: str) -> int:
        """租户当日已登记页数(含取消/失败终态与当前 RUNNING;用于日页预算)。"""
        return int(
            (
                await self._s.execute(
                    text(
                        f"SELECT COALESCE(SUM(pages_total), 0)"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                        " FROM rag.document_import_jobs"
                        " WHERE tenant_id=:t AND created_at::date = current_date"
                        f"   AND status IN ('{QUEUED}','{RUNNING}',"
                        f"'{SUCCEEDED}','{FAILED}','{CANCELLED}')"
                    ),
                    {"t": tenant_id},
                )
            ).scalar_one()
        )

    async def reserve_pages(
        self, *, tenant_id: str, job_id: str, page_count: int, limit: int
    ) -> bool:
        """事务内原子检查并预占租户日页预算;超限/作业已不可运行返回 False。"""
        await self._s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:t, 0))"),
            {"t": tenant_id},
        )
        used = int(
            (
                await self._s.execute(
                    text(
                        f"SELECT COALESCE(SUM(pages_total), 0)"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                        " FROM rag.document_import_jobs"
                        " WHERE tenant_id=:t AND created_at::date = current_date"
                        f"   AND status IN ('{QUEUED}','{RUNNING}',"
                        f"'{SUCCEEDED}','{FAILED}','{CANCELLED}')"
                    ),
                    {"t": tenant_id},
                )
            ).scalar_one()
        )
        if used + page_count > limit:
            await self._s.rollback()
            return False
        hit = (
            await self._s.execute(
                text(
                    f"UPDATE rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                    " SET pages_total=:total, pages_done=0, updated_at=now()"
                    f" WHERE id=:i AND status='{RUNNING}'"
                    " RETURNING id"
                ),
                {"i": job_id, "total": page_count},
            )
        ).scalar_one_or_none()
        if hit is None:
            await self._s.rollback()
            return False
        await self._s.commit()
        return True

    async def expired_terminal_jobs(
        self, *, retention_sec: int, limit: int = 100
    ) -> list[dict[str, Any]]:
        """终态且超过保留期的作业(源文件清理候选)。"""
        # cutoff 与 finished_at 同用库时钟,避免宿主/库时钟偏差改变保留语义
        rows = (
            (
                await self._s.execute(
                    text(
                        f"SELECT id, source_path FROM rag.document_import_jobs"  # noqa: S608  # '{QUEUED}' 等为模块级状态常量
                        f" WHERE status IN ('{SUCCEEDED}','{FAILED}','{CANCELLED}')"
                        "   AND finished_at IS NOT NULL"
                        "   AND finished_at < now()"
                        "     - make_interval(secs => CAST(:retention AS double precision))"
                        "   AND source_path <> ''"
                        " ORDER BY finished_at LIMIT :l"
                    ),
                    {"retention": retention_sec, "l": limit},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    async def clear_source_path(self, job_id: str) -> None:
        """源文件删除后清空路径,防重复清理。"""
        await self._s.execute(
            text(
                "UPDATE rag.document_import_jobs SET source_path='', updated_at=now()"
                " WHERE id=:i AND source_path <> ''"
            ),
            {"i": job_id},
        )
        await self._s.commit()


class DocumentImportStorage:
    """源文件落盘/读取/清理;路径只由 tenant/job UUID 派生。"""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _source_path(self, tenant_id: str, job_id: str) -> Path:
        """校验 UUID 后返回 root/tenant/job/source;不接受用户文件名。"""
        tenant = str(uuid.UUID(str(tenant_id)))
        job = str(uuid.UUID(str(job_id)))
        return self.root / tenant / job / "source"

    def _resolve(self, rel_path: str) -> Path:
        """相对路径解析并限制在 root 内(防路径穿越)。"""
        path = (self.root / rel_path).resolve()
        try:
            path.relative_to(self.root)
        except ValueError as e:
            raise ValueError("源文件路径越界") from e
        return path

    async def save_source(self, *, tenant_id: str, job_id: str, data: bytes) -> str:
        """原子写入源文件并返回相对路径;不把文件名写进路径。"""
        dest = self._source_path(tenant_id, job_id)

        def _write() -> str:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name("source.tmp")
            try:
                tmp.write_bytes(data)
                tmp.chmod(0o600)
                tmp.replace(dest)
            except Exception:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise
            return str(dest.relative_to(self.root))

        return await asyncio.to_thread(_write)

    async def read_source(self, rel_path: str) -> bytes:
        """读取源文件;越界/缺失显式失败。"""
        return await asyncio.to_thread(self.source_path(rel_path).read_bytes)

    def source_path(self, rel_path: str) -> Path:
        """源文件绝对路径(仅限 root 内;worker 解析 PDF/文本用)。"""
        return self._resolve(rel_path)

    async def delete_source(self, rel_path: str) -> None:
        """删除源文件并清理空的 job 目录;缺失幂等。"""
        path = self._resolve(rel_path)

        def _delete() -> None:
            for candidate in (path, path.with_name("source.tmp")):
                if candidate.exists():
                    candidate.unlink()
            with contextlib.suppress(OSError):
                path.parent.rmdir()

        await asyncio.to_thread(_delete)


async def apply_import_result(
    repo: "SqlDocumentRepo",
    *,
    job: Mapping[str, Any],
    chunks: list[dict[str, object]],
    vectors: list[list[float] | None],
    pages: list[dict[str, object]],
    parse_profile: str,
    parser_version: str,
    commit: bool = True,
) -> str:
    """整份文档成功后原子替换:documents/chunks/pages 同事务提交。

    调用前所有页必须已成功;任何异常 rollback,旧文档/块/页面保持原状。
    commit=False 供调用方把作业终态并入同一事务。
    """
    try:
        document_id = await repo.replace_document(
            tenant_id=str(job["tenant_id"]),
            datasource_key=str(job["datasource_key"]),
            doc_name=str(job["doc_name"]),
            content_hash=str(job["content_hash"]),
            chunks=chunks,
            vectors=vectors,
            pages=pages,
            parse_profile=parse_profile,
            parser_version=parser_version,
            page_count=len(pages),
        )
        if commit:
            await repo.commit()
    except Exception:
        await repo.rollback()
        raise
    return document_id


async def cleanup_expired_sources(
    repo: DocumentImportRepo,
    storage: DocumentImportStorage,
    *,
    retention_sec: int,
) -> int:
    """清理超过保留期的终态源文件;单条失败不影响其余。"""
    candidates = await repo.expired_terminal_jobs(retention_sec=retention_sec)
    cleaned = 0
    for job in candidates:
        try:
            await storage.delete_source(str(job["source_path"]))
        except (OSError, ValueError):
            continue
        await repo.clear_source_path(str(job["id"]))
        cleaned += 1
    return cleaned

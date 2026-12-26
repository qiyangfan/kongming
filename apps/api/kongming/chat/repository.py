"""会话和消息持久化:归属检查在仓储层收口;写错误转 ChatStoreError,读错误保留原异常。"""

import functools
import json
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from kongming import tenant
from kongming.chat.models import MessageMeta, SessionSummaryState, Suggestion
from kongming.chat.ports import ChatStoreError
from kongming.db import uuid7
from kongming.sql_util import contains_like_pattern


def _store_error_boundary[**P, R](
    fn: Callable[P, Coroutine[Any, Any, R]],
) -> Callable[P, Coroutine[Any, Any, R]]:
    """写路径转译边界:SQLAlchemyError → ChatStoreError。

    只加在 service 容错段覆盖的写方法与 commit 上;读路径不加
    (service 不容错,原异常冒出维持 500 既定语义)。
    返回类型保持 typing.Coroutine:mypy 仅认此形态;pyright 对 async def
    成员推导 CoroutineType,故 ports 侧对应成员以 def+Coroutine 显式
    形态声明(两侧类型系统对该组合均精确匹配)。
    """

    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await fn(*args, **kwargs)
        except SQLAlchemyError as e:
            raise ChatStoreError(str(e)) from e

    return wrapper


_INSERT_MESSAGE_SQL = (
    "INSERT INTO public.chat_message"
    " (id, session_id, role, question, sql_text, result_json, summary,"
    "  status, attachments, trace_id, retry_count, resolved_question,"
    "  prompt_version, fallback_type, stage_trace, created_at)"
    " VALUES (:id, :s, :role, :q, :sql, :rj, :sum, :st,"
    "         CAST(:att AS jsonb), :tid, :rc, :rq, :pv, :fb,"
    "         CAST(:stg AS jsonb), COALESCE(CAST(:cat AS timestamptz), now()))"
)


def _jsonb(value: object) -> str:
    """JSON 列参数编码(保留中文原文)。"""
    return json.dumps(value, ensure_ascii=False)


def _jsonb_or_none(value: object | None) -> str | None:
    """可选 JSON 列:空值写 NULL,便于 DISTINCT ON 等按 NULL 判无轨迹。"""
    return _jsonb(value) if value is not None else None


def _is_uuid(value: str) -> bool:
    """会话标识形态校验:非 UUID 直接按不存在处理(不放大成类型转换 500)。"""
    try:
        UUID(value)
    except ValueError:
        return False
    return True


class ChatRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def find_bound_tenant(self, *, user_id: str, tenant_key: str) -> str | None:
        """显式租户白名单校验:命中(绑定 + ACTIVE)返回 tenant_id,否则 None;
        单一真理源在 kongming.tenant(五处同构 SQL 唯一定义)。"""
        return await tenant.bound_tenant_id(self._s, user_id=user_id, tenant_key=tenant_key)

    async def find_default_tenant(self, *, user_id: str) -> tuple[str, str] | None:
        """用户默认租户:default 优先,否则最早授予(multitenant spec);返回 (id, key)。"""
        return await tenant.default_tenant(self._s, user_id=user_id)

    @_store_error_boundary
    async def create_session(
        self, *, user_id: str, tenant_id: str, title: str, datasource_key: str
    ) -> str:
        sid = str(uuid7())
        await self._s.execute(
            text(
                "INSERT INTO public.chat_session (id, user_id, tenant_id, datasource_key, title)"
                " VALUES (:id, :u, :t, :ds, :title)"
            ),
            {"id": sid, "u": user_id, "t": tenant_id, "ds": datasource_key, "title": title},
        )
        return sid

    async def find_session_owned(
        self, *, session_id: str, user_id: str, tenant_id: str
    ) -> str | None:
        """归属校验:命中(同用户同租户)返回 session_id,否则 None(不存在/越权同形)。

        非 UUID 形态直接按不存在处理(避免类型转换异常放大成 500)。
        """
        if not _is_uuid(session_id):
            return None
        sid = (
            await self._s.execute(
                text(
                    "SELECT id FROM public.chat_session"
                    " WHERE id = :id AND user_id = :u AND tenant_id = :t"
                ),
                {"id": session_id, "u": user_id, "t": tenant_id},
            )
        ).scalar_one_or_none()
        return None if sid is None else str(sid)  # asyncpg 返回 UUID 对象,统一 str

    async def find_explain_target(
        self, *, message_id: str, user_id: str, tenant_id: str
    ) -> dict[str, object] | None:
        """执行计划定位:消息 JOIN 会话做归属收口(不存在/越权同形 None);
        顺带取会话落库的 datasource_key(快照语义,非切换器实时值)。"""
        row = (
            (
                await self._s.execute(
                    text(
                        "SELECT m.id, m.sql_text, m.session_id, s.datasource_key"
                        " FROM public.chat_message m"
                        " JOIN public.chat_session s ON s.id = m.session_id"
                        " WHERE m.id = :mid AND s.user_id = :u AND s.tenant_id = :t"
                        " AND m.role = 'ASSISTANT'"  # 锚定 assistant 产出消息
                    ),
                    {"mid": message_id, "u": user_id, "t": tenant_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else dict(row)

    @_store_error_boundary
    async def touch_session(self, session_id: str) -> None:
        await self._s.execute(
            text("UPDATE public.chat_session SET updated_at = now() WHERE id = :id"),
            {"id": session_id},
        )

    async def list_sessions(
        self, *, user_id: str, tenant_id: str, limit: int, keyword: str = ""
    ) -> list[dict[str, object]]:
        """本人本租户会话列表,updated_at 倒序(id DESC 作时序 tiebreak)。

        keyword 非空时按「标题 OR user 问句(EXISTS)」ILIKE 包含匹配(会话搜索);
        ESCAPE '\' + contains_like_pattern 转义使 %/_/\\ 按字面;
        kw = '' 短路使空白词零行为变更(与 system/datasource 域同构)。
        """
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, title, updated_at FROM public.chat_session s"
                        " WHERE s.user_id = :u AND s.tenant_id = :t"
                        " AND (:kw = '' OR s.title ILIKE :p ESCAPE '\\'"
                        " OR EXISTS (SELECT 1 FROM public.chat_message m"
                        "            WHERE m.session_id = s.id AND m.role = 'USER'"
                        "            AND m.question ILIKE :p ESCAPE '\\'))"
                        " ORDER BY updated_at DESC, id DESC LIMIT :n"
                    ),
                    {
                        "u": user_id,
                        "t": tenant_id,
                        "kw": keyword,
                        "p": contains_like_pattern(keyword),
                        "n": limit,
                    },
                )
            )
            .mappings()
            .all()
        )
        return [
            {"id": str(r["id"]), "title": str(r["title"]), "updated_at": r["updated_at"]}
            for r in rows
        ]

    @_store_error_boundary
    async def rename_session(
        self, *, session_id: str, user_id: str, tenant_id: str, title: str
    ) -> dict[str, object] | None:
        """重命名:归属校验并入 UPDATE 的 WHERE(原子,无先查后改窗口),
        同时刷新 updated_at(与上游 renameSession 同构);未命中返回 None。"""
        if not _is_uuid(session_id):
            return None
        row = (
            (
                await self._s.execute(
                    text(
                        "UPDATE public.chat_session SET title = :title, updated_at = now()"
                        " WHERE id = :id AND user_id = :u AND tenant_id = :t"
                        " RETURNING id, title, updated_at"
                    ),
                    {"title": title, "id": session_id, "u": user_id, "t": tenant_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        return {
            "id": str(row["id"]),
            "title": str(row["title"]),
            "updated_at": row["updated_at"],
        }

    async def get_session_title(self, session_id: str) -> str | None:
        """标题单读(改写守卫用;会话被并发删除返回 None)。"""
        v = (
            await self._s.execute(
                text("SELECT title FROM public.chat_session WHERE id = :id"),
                {"id": session_id},
            )
        ).scalar_one_or_none()
        return None if v is None else str(v)

    async def first_user_question(self, session_id: str) -> str | None:
        """首条 user 问句(标题改写素材与守卫基准);无消息返回 None。"""
        v = (
            await self._s.execute(
                text(
                    "SELECT question FROM public.chat_message"
                    " WHERE session_id = :s AND role = 'USER' AND question IS NOT NULL"
                    " ORDER BY created_at ASC, id ASC LIMIT 1"
                ),
                {"s": session_id},
            )
        ).scalar_one_or_none()
        return None if v is None else str(v)

    @_store_error_boundary
    async def update_title_if_current(
        self, *, session_id: str, expected: str, new_title: str
    ) -> int:
        """LLM 标题改写条件回写:仅当当前标题仍等于首问截断值时更新——
        人工重命名(含与 LLM 回调的竞态)永不被自动改写覆盖;返回受影响行数。
        不刷新 updated_at:自动改写非用户活动,不应把老会话顶到列表前。"""
        res = cast(
            "CursorResult[object]",  # DML 语句的 execute 结果为 CursorResult(有 rowcount)
            await self._s.execute(
                text(
                    "UPDATE public.chat_session SET title = :new"
                    " WHERE id = :id AND title = :expected"
                ),
                {"new": new_title, "id": session_id, "expected": expected},
            ),
        )
        return res.rowcount

    async def list_messages(
        self, *, session_id: str, limit: int | None = None
    ) -> list[dict[str, object]]:
        """会话全部消息,创建时间升序(id ASC tiebreak,与补全取数对偶);
        增 rating/corrected_sql 反馈状态列(回显用);
        增会话 datasource_key(JOIN 会话快照,artifacts 重算兜底用);
        增 attachments(附件摘要回显)。
        limit:有界读取(报告素材摘要等只需尾部的场景防大结果_json 放大);
        取「最近 limit 条」仍按时间升序返回。None=全量(既有调用方)。"""
        bounded = " LIMIT :lim" if limit is not None else ""
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, role, question, sql_text, result_json,"  # noqa: S608 —— bounded 为受控常量片段
                        " summary, status, rating, corrected_sql, feedback_comment,"
                        " attachments, datasource_key"
                        " FROM ("
                        "  SELECT m.id, m.role, m.question, m.sql_text, m.result_json,"
                        "   m.summary, m.status, m.rating, m.corrected_sql, m.feedback_comment,"
                        "   m.attachments, s.datasource_key, m.created_at"
                        "  FROM public.chat_message m"
                        "  JOIN public.chat_session s ON s.id = m.session_id"
                        "  WHERE m.session_id = :s"
                        "  ORDER BY m.created_at DESC, m.id DESC"
                        + bounded
                        + " ) recent ORDER BY created_at ASC, id ASC"
                    ),
                    ({"s": session_id, "lim": limit} if limit is not None else {"s": session_id}),
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    @_store_error_boundary
    async def delete_session(self, *, session_id: str, user_id: str, tenant_id: str) -> bool:
        """归属校验 + 删除一条 SQL(原子,无先查后删竞态窗口);未命中(不存在/
        越权同形)返回 False。消息经 ON DELETE CASCADE 级联清除。"""
        res = await self._s.execute(
            text(
                "DELETE FROM public.chat_session"
                " WHERE id = :id AND user_id = :u AND tenant_id = :t RETURNING id"
            ),
            {"id": session_id, "u": user_id, "t": tenant_id},
        )
        return res.scalar_one_or_none() is not None

    @_store_error_boundary
    async def insert_message(
        self,
        *,
        session_id: str,
        role: str,
        question: str | None = None,
        sql_text: str | None = None,
        result_json: str | None = None,
        summary: str | None = None,
        status: str,
        attachments: list[dict[str, object]] | None = None,
        meta: MessageMeta | None = None,
        created_at: datetime | None = None,
    ) -> str:
        meta = meta or MessageMeta()
        mid = str(uuid7())
        await self._s.execute(
            text(_INSERT_MESSAGE_SQL),
            {
                "id": mid,
                "s": session_id,
                "role": role,
                "q": question,
                "sql": sql_text,
                "rj": result_json,
                "sum": summary,
                "st": status,
                "att": _jsonb(attachments or []),
                "tid": meta.trace_id,
                "rc": meta.retry_count,
                "rq": meta.resolved_question,
                "pv": meta.prompt_version,
                "fb": meta.fallback_type,
                "stg": _jsonb_or_none(meta.stage_trace),
                "cat": created_at,
            },
        )
        return mid

    async def message_created_at(self, *, message_id: str) -> datetime | None:
        """消息落库时刻(已取消行沿用原轮用户消息的时刻,保证历史按轮排序)。"""
        row = await self._s.execute(
            text("SELECT created_at FROM public.chat_message WHERE id = :id"),
            {"id": message_id},
        )
        return cast("datetime | None", row.scalar_one_or_none())

    async def last_fallback_type(self, session_id: str) -> str | None:
        """最近一条 assistant 消息的兜底分类(澄清防循环判据;无消息/无
        分类 → None)。id(UUID v7)作 tiebreak,与 recent_user_questions 同款。"""
        row = (
            await self._s.execute(
                text(
                    "SELECT fallback_type FROM public.chat_message"
                    " WHERE session_id = :s AND role = 'ASSISTANT'"
                    " ORDER BY created_at DESC, id DESC LIMIT 1"
                ),
                {"s": session_id},
            )
        ).scalar()
        return str(row) if row else None

    async def recent_user_questions(self, session_id: str, *, limit: int = 5) -> list[str]:
        """最近 N 条 user 问句,旧→新(chat spec「多轮上下文后端补全」)。

        id(UUID v7)作 tiebreak:同事务/同毫秒多行时序仍确定。
        """
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT question FROM public.chat_message"
                        " WHERE session_id = :s AND role = 'USER' AND question IS NOT NULL"
                        " ORDER BY created_at DESC, id DESC LIMIT :n"
                    ),
                    {"s": session_id, "n": limit},
                )
            )
            .scalars()
            .all()
        )
        return [str(q) for q in reversed(rows)]

    async def assistant_message_by_trace(
        self, *, trace_id: str, user_id: str
    ) -> dict[str, object] | None:
        """按 trace_id 取本人最近一条 assistant 消息(id/status/summary);
        经会话归属收口(他人或不存在的 trace 同形 None)。"""
        row = (
            (
                await self._s.execute(
                    text(
                        "SELECT m.id, m.status, m.summary FROM public.chat_message m"
                        " JOIN public.chat_session s ON s.id = m.session_id"
                        " WHERE m.trace_id = :tid AND m.role = 'ASSISTANT' AND s.user_id = :u"
                        " ORDER BY m.created_at DESC, m.id DESC LIMIT 1"
                    ),
                    {"tid": trace_id, "u": user_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else dict(row)

    @_store_error_boundary
    async def commit(self) -> None:
        """事务提交(ChatRepo 端口,构造反转);失败转译 ChatStoreError。"""
        await self._s.commit()

    async def rollback(self) -> None:
        """事务回滚(ChatRepo 端口);不转译——容错段内再失败逃逸为既定语义。"""
        await self._s.rollback()


class SqlSessionSummaryStore:
    """会话前情摘要持久化(SessionSummaryStore 端口实现;与消息仓储共用会话)。"""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get_state(self, session_id: str) -> SessionSummaryState | None:
        """读取摘要状态;非 UUID 或会话不存在返回 None。"""
        if not _is_uuid(session_id):
            return None
        row = (
            (
                await self._s.execute(
                    text(
                        "SELECT context_summary, summary_watermark, summary_revision"
                        " FROM public.chat_session WHERE id = :id"
                    ),
                    {"id": session_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        watermark = row["summary_watermark"]
        return SessionSummaryState(
            summary=str(row["context_summary"] or ""),
            watermark=None if watermark is None else str(watermark),
            revision=int(row["summary_revision"] or 0),
        )

    async def get_summary(self, session_id: str) -> str:
        """摘要正文单读(注入用);无摘要/会话不存在返回空串。"""
        state = await self.get_state(session_id)
        return "" if state is None else state.summary

    async def messages_after(
        self, session_id: str, watermark: str | None
    ) -> list[dict[str, object]]:
        """水位之后的消息(旧→新):USER 问句与 ASSISTANT 摘要字段。

        水位按消息 id 过滤(uuid7 单调);None=尚未摘要,取全部消息。
        非 UUID 会话返回空(与不存在同形)。
        """
        if not _is_uuid(session_id):
            return []
        # 空水位用 uuid 零值(小于任何 uuid7),避免 NULL 参数在 asyncpg 侧
        # 无法推断类型;水位来自库内消息 id,正常路径恒为合法 UUID。
        floor = watermark if watermark is not None and _is_uuid(watermark) else str(UUID(int=0))
        rows = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, role, question, summary FROM public.chat_message"
                        " WHERE session_id = :s AND id > CAST(:wm AS uuid)"
                        " ORDER BY created_at ASC, id ASC"
                    ),
                    {"s": session_id, "wm": floor},
                )
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    @_store_error_boundary
    async def cas_update(
        self, *, session_id: str, seen_revision: int, summary: str, watermark: str
    ) -> bool:
        """按版本条件写摘要:并发败者不覆盖胜者;命中返回 True。"""
        if not _is_uuid(session_id):
            return False
        row = await self._s.execute(
            text(
                "UPDATE public.chat_session"
                " SET context_summary = :sum, summary_watermark = CAST(:wm AS uuid),"
                " summary_revision = summary_revision + 1"
                " WHERE id = :id AND summary_revision = :seen"
                " RETURNING summary_revision"
            ),
            {"sum": summary, "wm": watermark, "id": session_id, "seen": seen_revision},
        )
        return row.scalar_one_or_none() is not None


class SqlTurnStateStore:
    """轮状态持久化(TurnStateStore 端口实现;与消息仓储共用同一 AsyncSession)。"""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    @_store_error_boundary
    async def insert_turn(self, *, trace_id: str, session_id: str, user_id: str) -> bool:
        """插在途轮(RUNNING);trace 冲突返回 False(调用方换新 trace 重试)。"""
        result = cast(
            "CursorResult[Any]",
            await self._s.execute(
                text(
                    "INSERT INTO public.chat_turns (id, trace_id, session_id, user_id, status)"
                    " VALUES (:id, :tid, :sid, :uid, 'RUNNING')"
                    " ON CONFLICT (trace_id) DO NOTHING"
                ),
                {"id": str(uuid7()), "tid": trace_id, "sid": session_id, "uid": user_id},
            ),
        )
        return result.rowcount == 1

    @_store_error_boundary
    async def settle_turn(
        self,
        *,
        trace_id: str,
        session_id: str,
        status: str,
        assistant_message_id: str | None = None,
    ) -> None:
        """收敛轮终态:只动本会话的 RUNNING 行(首个终态即权威;trace 冲突不越会话)。"""
        await self._s.execute(
            text(
                "UPDATE public.chat_turns SET status = :st,"
                " assistant_message_id = COALESCE(CAST(:mid AS uuid), assistant_message_id),"
                " updated_at = now()"
                " WHERE trace_id = :tid AND session_id = CAST(:sid AS uuid)"
                " AND status = 'RUNNING'"
            ),
            {"st": status, "mid": assistant_message_id, "tid": trace_id, "sid": session_id},
        )

    @_store_error_boundary
    async def attach_turn_message(
        self, *, trace_id: str, session_id: str, message_id: str | None
    ) -> None:
        """回写应答行 id(崩溃收尾已置 FAILED,此处不走 RUNNING 条件;按会话收口)。"""
        await self._s.execute(
            text(
                "UPDATE public.chat_turns SET assistant_message_id = CAST(:mid AS uuid),"
                " updated_at = now() WHERE trace_id = :tid AND session_id = CAST(:sid AS uuid)"
            ),
            {"mid": message_id, "tid": trace_id, "sid": session_id},
        )

    async def latest_turn(self, *, session_id: str) -> dict[str, object] | None:
        """会话最近一轮状态行(重看端点解析当前轮;无行 → None)。"""
        row = (
            (
                await self._s.execute(
                    text(
                        "SELECT id, trace_id, status, assistant_message_id, created_at"
                        " FROM public.chat_turns WHERE session_id = :s"
                        " ORDER BY created_at DESC, id DESC LIMIT 1"
                    ),
                    {"s": session_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        return {
            "id": str(row["id"]),
            "trace_id": str(row["trace_id"]),
            "status": str(row["status"]),
            "assistant_message_id": (
                str(row["assistant_message_id"])
                if row["assistant_message_id"] is not None
                else None
            ),
        }

    @_store_error_boundary
    async def claim_dangling_turns(
        self, *, limit: int = 100, created_before: datetime | None = None
    ) -> list[dict[str, object]]:
        """原子认领悬空 RUNNING 轮并置 FAILED(SKIP LOCKED,多实例不双写)。

        created_before 限定扫描起点之前已存在的行(启动扫描分批续扫时不认领
        扫描开始后新发起的活跃轮)。认领即终态:崩溃在收尾中途时该轮已非
        RUNNING,下次扫描不再碰(极小概率「轮 FAILED 而应答行缺失」为登记边界)。
        """
        rows = (
            (
                await self._s.execute(
                    text(
                        "WITH claimed AS ("
                        " SELECT id FROM public.chat_turns"
                        " WHERE status = 'RUNNING'"
                        " AND (CAST(:cutoff AS timestamptz) IS NULL"
                        "      OR created_at <= CAST(:cutoff AS timestamptz))"
                        " ORDER BY created_at LIMIT :n"
                        " FOR UPDATE SKIP LOCKED)"
                        " UPDATE public.chat_turns t"
                        " SET status = 'FAILED', updated_at = now()"
                        " FROM claimed c WHERE t.id = c.id"
                        " RETURNING t.trace_id, t.session_id, t.user_id"
                    ),
                    {"n": limit, "cutoff": created_before},
                )
            )
            .mappings()
            .all()
        )
        return [
            {
                "trace_id": str(row["trace_id"]),
                "session_id": str(row["session_id"]),
                "user_id": str(row["user_id"]),
            }
            for row in rows
        ]


class SuggestionRepository:
    """建议问题缓存读写:chat_suggestion 表。

    与 ChatRepository 共享同一请求会话(同事务语义):
    datasource 管理事务内的级联失效(Evictor 绑定)与建议 upsert/commit
    在各自请求里走本类;lock 为事务级咨询锁,commit/rollback 即释放。
    """

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def find(self, *, tenant_id: str, datasource_key: str) -> Suggestion | None:
        """读缓存建议问题(tenant+datasource 唯一键;无记录返回 None)。"""
        row = (
            (
                await self._s.execute(
                    text(
                        "SELECT tenant_id, datasource_key, questions"
                        " FROM public.chat_suggestion"
                        " WHERE tenant_id=:t AND datasource_key=:k"
                    ),
                    {"t": tenant_id, "k": datasource_key},
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        return Suggestion(
            tenant_id=str(row["tenant_id"]),
            datasource_key=str(row["datasource_key"]),
            questions=[str(q) for q in row["questions"]],
        )

    @_store_error_boundary
    async def lock(self, lock_key: str) -> None:
        """事务级咨询锁(并发防击穿):同 key 并发首访串行化,
        取锁后复查缓存命中即免重复生成;commit/rollback 自动释放。"""
        await self._s.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": lock_key}
        )

    @_store_error_boundary
    async def upsert(self, suggestion: Suggestion) -> None:
        """幂等落库(唯一约束兜底并发双写;覆盖写保持最新生成结果)。"""
        await self._s.execute(
            text(
                "INSERT INTO public.chat_suggestion"
                " (id, tenant_id, datasource_key, questions)"
                " VALUES (:id, :t, :k, CAST(:q AS jsonb))"
                " ON CONFLICT (tenant_id, datasource_key)"
                " DO UPDATE SET questions = EXCLUDED.questions, updated_at = now()"
            ),
            {
                "id": str(uuid7()),
                "t": suggestion.tenant_id,
                "k": suggestion.datasource_key,
                "q": json.dumps(suggestion.questions, ensure_ascii=False),
            },
        )

    @_store_error_boundary
    async def delete_by_datasource(self, datasource_key: str) -> None:
        """按数据源全租户级联失效(datasource 管理事务内调用)。"""
        await self._s.execute(
            text("DELETE FROM public.chat_suggestion WHERE datasource_key=:k"),
            {"k": datasource_key},
        )

    @_store_error_boundary
    async def commit(self) -> None:
        await self._s.commit()

    async def rollback(self) -> None:
        await self._s.rollback()

"""cron 调度器:lifespan 薄壳——30s tick
扫描到期 CRON 触发器;最小间隔保护与进行中 SKIPPED 判定;
执行走独立会话任务(不占调度循环)。

单进程形态:到期扫描(list_due_cron 等)是普通 SELECT,无数据库级
占位,双发互斥靠「只部署一个 api 进程」这一前提;重启补窗:
next_fire_at 持久化,重启后首轮扫描即补到期(未跑窗口不补跑,
语义=at-most-once)。多副本部署前必须先给三个 list_due_* 查询加
FOR UPDATE SKIP LOCKED 并在派发时占位,否则同一触发器会被每个
副本各触发一次。
"""

import asyncio
import contextlib
import datetime as dt
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any

from kongming.trigger.service import TriggerService
from kongming.tz import ASIA_SHANGHAI

log = logging.getLogger(__name__)

_TICK_SEC = 30

# 服务工厂:每次调用开独立会话,返回 (TriggerService, 关闭回调)
_ServiceFactory = Callable[[], Awaitable[tuple[TriggerService, Callable[[], Awaitable[None]]]]]

# 派发模板钩子:行→触发器占用键 / 撞占用时的跳过处理 / 行→执行协程
_RowKey = Callable[[dict[str, Any]], str]
_RowHook = Callable[[dict[str, Any]], "Coroutine[Any, Any, None]"]


def _cron_next_fire(row: dict[str, Any], now: dt.datetime) -> str | None:
    """按行内 cron 表达式重算下次触发时间;无表达式或表达式非法返回 None 止损。"""
    if not row.get("cron_expr"):
        return None
    from kongming.trigger.models import CronError, next_fire

    try:
        return next_fire(str(row["cron_expr"]), now).isoformat()
    except CronError:
        log.exception("trigger 重算 next_fire 失败,调度停止 id=%s", row.get("id"))
        return None


class TriggerScheduler:
    """30s tick 扫描;running 集合防同触发器并发堆积。"""

    def __init__(self, service_factory: _ServiceFactory | None) -> None:
        # None=工厂未注入(lifespan start 前),tick 直接空转;
        # 每个 tick/执行独立会话(短事务先例)
        self._factory = service_factory
        self._running: dict[str, asyncio.Task[None]] = {}
        self._task: asyncio.Task[None] | None = None

    def attach_factory(self, factory: _ServiceFactory) -> None:
        """lifespan 注入服务工厂(构造后一次性接线)。"""
        self._factory = factory

    def start(self) -> None:
        """启动调度循环(后台任务,不阻塞调用方)。"""
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        """停机:取消循环,并收割在飞 fire task(main.py archive_task 同款
        先例,防 run 落库半途)。"""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._running:
            await asyncio.gather(*self._running.values(), return_exceptions=True)

    @asynccontextmanager
    async def _session(
        self,
    ) -> AsyncGenerator[tuple[TriggerService, Callable[[], Awaitable[None]]] | None]:
        """开独立服务会话;工厂未注入时让出 None,调用方据此空转返回。"""
        factory = self._factory
        if factory is None:
            yield None
            return
        svc, close = await factory()
        try:
            yield svc, close
        finally:
            await close()

    async def _loop(self) -> None:
        """调度主循环:固定间隔 tick;单轮异常记录后下轮继续,不终止循环。"""
        while True:
            await asyncio.sleep(_TICK_SEC)
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("trigger 调度 tick 异常(下轮继续)", exc_info=True)

    async def _tick(self) -> None:
        """单轮扫描:cron/挂起重试/邮件三路共用同一 _running 互斥面。"""
        now = dt.datetime.now(ASIA_SHANGHAI)
        now_iso = now.isoformat()
        async with self._session() as session:
            if session is None:
                return
            due = await session[0].list_due(now_iso=now_iso)
        await self._dispatch_due(
            due,
            key=lambda row: str(row["id"]),
            skip=lambda row: self._record_skipped(row, "前次执行进行中"),
            guard=self._min_interval_ok,
            spawn=lambda row: self._fire_then_mark(str(row["id"])),
        )
        # 到期挂起重试扫描派发(与 cron 同 _running 互斥——重试执行中
        # cron 到期记 SKIPPED;cron 执行中重试到期则顺延)
        await self._tick_retries(now_iso=now_iso)
        # 到期邮件触发器轮询派发(轮询间隔独立于 cron 表达式;
        # 与 cron/重试共享 _running 互斥面,前次未完成记 SKIPPED)
        await self._tick_emails(now_iso=now_iso)

    async def _dispatch_due(
        self,
        rows: list[dict[str, Any]],
        *,
        key: _RowKey,
        skip: _RowHook,
        spawn: _RowHook,
        guard: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> None:
        """到期行统一派发模板:占用检查→done 残留清理→并发保护(跳过钩子)
        →后台任务写 _running;并发互斥语义单点收敛,三类触发器共享。"""
        for row in rows:
            tid = key(row)
            prev = self._running.get(tid)
            if prev is not None and not prev.done():
                await skip(row)
                continue
            self._running.pop(tid, None)
            if guard is not None and not await guard(row):
                continue
            task = asyncio.create_task(spawn(row))
            self._running[tid] = task
            # 收割异常(防 "never retrieved" 噪音)
            task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)

    async def _min_interval_ok(self, row: dict[str, Any]) -> bool:
        """最小间隔保护(spec「触发风暴」):未到间隔记 SKIPPED 并拦截派发;
        系统时间回拨致负 elapsed 按 0 计(恒 SKIPPED,调度不自毁)。"""
        last = row.get("last_fired_at")
        if last is None:
            return True
        elapsed = max(0.0, time.time() - last.timestamp())
        if elapsed < int(row["min_interval_sec"]):
            await self._record_skipped(row, "最小间隔保护")
            return False
        return True

    async def _tick_retries(self, *, now_iso: str) -> None:
        """扫描到期挂起重试并派发(调度重排):经同一 _running 互斥面,
        重试与普通触发共享「执行中永不并发」保护。"""
        async with self._session() as session:
            if session is None:
                return
            due = await session[0].list_due_retries(now_iso=now_iso)
        await self._dispatch_due(
            due,
            key=lambda row: str(row["trigger_id"]),
            skip=self._defer_retry,
            spawn=lambda row: self._fire_retry_then_close(str(row["trigger_id"]), str(row["id"])),
        )

    async def _fire_then_mark(self, trigger_id: str) -> None:
        """执行单个 cron 触发:目标执行失败只记录不回滚,节流推进
        (mark_fired)无论成败照做——目标副作用可能已发生,推进防
        无退避重触发;执行失败的重试交既有 PENDING 重试链(与邮件
        路径同一节流策略);重算失败置 NULL 止损并落 FAILED run。"""
        async with self._session() as session:
            if session is None:
                return
            svc = session[0]
            now = dt.datetime.now(ASIA_SHANGHAI)
            try:
                await svc.fire_cron(trigger_id=trigger_id)
            except Exception:
                log.warning("trigger 执行异常 id=%s", trigger_id, exc_info=True)
            row: dict[str, Any] | None = None
            try:
                row = await svc.get_def(trigger_id=trigger_id)
            except Exception:
                log.warning("trigger 读取定义异常 id=%s", trigger_id, exc_info=True)
            nxt = _cron_next_fire(row, now) if row else None
            if row and nxt is None and row.get("cron_expr"):
                # 重算失败(闰日跨 366 天窗等)——next_fire 置 NULL 停调度
                # 止损(防每 tick 重触发风暴),落 FAILED run
                await svc.record_failed(
                    tenant_id=str(row["tenant_id"]),
                    trigger_id=trigger_id,
                    reason="cron 下次触发计算失败,调度已停止(请检查表达式)",
                )
            try:
                await svc.mark_fired(
                    trigger_id=trigger_id, last_fired_iso=now.isoformat(), next_fire_iso=nxt
                )
            except Exception:
                log.warning("trigger 节流推进异常 id=%s", trigger_id, exc_info=True)
        self._running.pop(trigger_id, None)

    async def _fire_retry_then_close(self, trigger_id: str, run_id: str) -> None:
        """派发单个到期重试:服务侧同路执行+落定+链推进;占用 _running
        期间 cron 到期由既有保护记 SKIPPED。"""
        async with self._session() as session:
            if session is None:
                return
            try:
                await session[0].fire_retry(run_id=run_id)
            except Exception:
                log.warning("trigger 重试派发异常 run=%s", run_id, exc_info=True)
        self._running.pop(trigger_id, None)

    async def _defer_retry(self, run_row: dict[str, Any]) -> None:
        """挂起重试顺延:撞上在途执行推迟一个退避间隔。"""
        async with self._session() as session:
            if session is None:
                return
            await session[0].defer_retry(run_id=str(run_row["id"]))

    # ── 邮件入站轮询派发 ──

    async def _tick_emails(self, *, now_iso: str) -> None:
        """到期邮件触发器派发:轮询间隔(next_fire_at 节流)到期即轮;
        前次轮询未完成记 SKIPPED(复用并发保护语义)且节流照推进。"""
        async with self._session() as session:
            if session is None:
                return
            due = await session[0].list_due_emails(now_iso=now_iso)
        await self._dispatch_due(
            due,
            key=lambda row: str(row["id"]),
            skip=self._record_email_skipped,
            spawn=lambda row: self._poll_email_then_mark(
                str(row["id"]), int(row.get("imap_poll_interval_sec") or 300)
            ),
        )

    async def _poll_email_then_mark(self, trigger_id: str, interval_sec: int) -> None:
        """单触发器轮询:轮询永不逃逸;节流无论成败照推进
        (失败按间隔再试,不堆积)。"""
        async with self._session() as session:
            if session is None:
                return
            svc = session[0]
            try:
                await svc.poll_email(trigger_id=trigger_id)
            except Exception:
                log.warning("trigger 邮件轮询异常 id=%s", trigger_id, exc_info=True)
            try:
                await svc.mark_email_polled(trigger_id=trigger_id, interval_sec=interval_sec)
            except Exception:
                log.warning("trigger 邮件轮询节流推进异常 id=%s", trigger_id, exc_info=True)
        self._running.pop(trigger_id, None)

    async def _record_email_skipped(self, row: dict[str, Any]) -> None:
        """前次轮询未完成 → SKIPPED:复用并发保护语义;节流推进防
        每 tick 重复判 SKIPPED。"""
        async with self._session() as session:
            if session is None:
                return
            svc = session[0]
            await svc.record_skipped(
                tenant_id=str(row["tenant_id"]), trigger_id=str(row["id"]), reason="前次轮询进行中"
            )
            await svc.mark_email_polled(
                trigger_id=str(row["id"]),
                interval_sec=int(row.get("imap_poll_interval_sec") or 300),
            )

    async def _record_skipped(self, row: dict[str, Any], reason: str) -> None:
        """记 SKIPPED run;cron 触发器同时推进 next_fire——跳过也要推进,
        否则每 tick 重复判 SKIPPED。"""
        async with self._session() as session:
            if session is None:
                return
            svc = session[0]
            await svc.record_skipped(
                tenant_id=str(row["tenant_id"]), trigger_id=str(row["id"]), reason=reason
            )
            if not row.get("cron_expr"):
                return
            now = dt.datetime.now(ASIA_SHANGHAI)
            nxt = _cron_next_fire(row, now)
            last = row.get("last_fired_at")
            await svc.mark_fired(
                trigger_id=str(row["id"]),
                last_fired_iso=last.isoformat() if last else now.isoformat(),
                next_fire_iso=nxt,
            )

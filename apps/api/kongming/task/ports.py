"""task 持久化端口,供用例层通过接口依赖存储实现。"""

from dataclasses import dataclass
from typing import Any, Protocol

from kongming.task.models import StepPlan


class TaskReadRepo(Protocol):
    async def insert_task(
        self,
        *,
        task_id: str,
        tenant_id: str,
        user_id: str,
        session_id: str | None,
        goal: str,
        datasource_key: str,
        budget_config: dict[str, int],
        trace_root: str | None,
    ) -> str: ...

    async def get_task(
        self, *, task_id: str, tenant_id: str, user_id: str
    ) -> dict[str, Any] | None: ...

    async def list_tasks(
        self, *, tenant_id: str, user_id: str, page: int, size: int, status: str | None = None
    ) -> tuple[list[dict[str, Any]], int]: ...

    async def get_task_system(self, *, task_id: str, tenant_id: str) -> dict[str, Any] | None: ...

    async def transition_task_system(
        self,
        *,
        task_id: str,
        tenant_id: str,
        from_status: str,
        to_status: str,
        fail_reason: str | None = None,
        event: dict[str, object] | None = None,
        expect_epoch: int | None = None,
    ) -> bool: ...

    async def transition_task(
        self,
        *,
        task_id: str,
        tenant_id: str,
        user_id: str,
        from_status: str,
        to_status: str,
        fail_reason: str | None = None,
        budget_used: dict[str, object] | None = None,
        event: dict[str, object] | None = None,
        expect_version: int | None = None,
    ) -> dict[str, Any] | None: ...


class TaskWriteRepo(Protocol):
    """步骤账本写入端口(CAS 迁移、插步、预算累加与事件追加)。"""

    async def commit(self) -> None:
        """提交当前事务(审计事件留痕专用:拒绝路径上事件必须先于异常落库)。"""
        ...

    async def insert_steps(
        self, *, task_id: str, plans: list[StepPlan], start_ord: int
    ) -> list[dict[str, Any]]: ...

    async def get_steps(self, *, task_id: str) -> list[dict[str, Any]]: ...

    async def transition_step(
        self,
        *,
        step_id: str,
        task_id: str,
        from_status: str,
        to_status: str,
        evidence: dict[str, object] | None = None,
        fail_reason: str | None = None,
        checkpoint: dict[str, object] | None = None,
        clear_confirm: bool = False,
        mark_started: bool = False,
        expect_epoch: int | None = None,
    ) -> bool: ...

    async def first_executable_step(self, *, task_id: str) -> dict[str, Any] | None: ...


class TaskRepo(TaskReadRepo, TaskWriteRepo, Protocol):
    """任务主链仓储组合端口:读侧 + 写侧(各子服务按需只依赖所用子集)。"""

    async def get_step(self, *, task_id: str, step_id: str) -> dict[str, Any] | None: ...

    async def requeue_running_steps(self, *, task_id: str) -> int: ...

    async def cancel_open_steps(self, *, task_id: str) -> int: ...

    async def lock_task(self, *, task_id: str) -> bool: ...

    async def append_task_event(self, *, task_id: str, event: dict[str, object]) -> None: ...

    async def expire_stale_approvals(self) -> int: ...

    async def budget_accumulate(
        self, *, task_id: str, steps: int = 0, tokens: int = 0, elapsed_ms: int = 0
    ) -> dict[str, Any] | None: ...

    async def mark_interrupted_stale(self) -> int: ...

    async def bump_dispatch_epoch(self, *, task_id: str) -> int | None: ...

    async def list_stale_inflight(self, *, stale_sec: int) -> list[dict[str, Any]]: ...

    async def pending_confirm_step(
        self, *, task_id: str, step_id: str
    ) -> dict[str, Any] | None: ...


class CollabLedgerRepo(Protocol):
    """协作账本端口(协作拓扑声明、运行/worker/圆桌轮次;协作用例簇专用)。"""

    async def update_step_topology(
        self, *, task_id: str, step_id: str, topology: dict[str, object]
    ) -> bool: ...

    async def insert_collab_run(
        self,
        *,
        run_id: str,
        task_id: str,
        step_id: str,
        tenant_id: str,
        topology: dict[str, object],
        depth: int,
    ) -> None: ...

    async def supersede_open_collab_runs(self, *, task_id: str, step_id: str) -> int: ...

    async def cancel_open_collab(self, *, task_id: str) -> int: ...

    async def get_collab_run_system(
        self, *, run_id: str, task_id: str, tenant_id: str
    ) -> dict[str, Any] | None: ...

    async def insert_collab_worker(
        self, *, run_id: str, worker_no: int, subgoal: str, bot_key: str | None, trace_id: str
    ) -> bool: ...

    async def skip_open_collab_workers(self, *, run_id: str) -> int: ...

    async def finish_collab_worker(
        self,
        *,
        run_id: str,
        worker_no: int,
        status: str,
        conclusion: dict[str, object],
        evidence: dict[str, object],
        usage: dict[str, object],
        trace_id: str,
    ) -> bool: ...

    async def finish_collab_run(self, *, run_id: str, status: str, verdict: str | None) -> bool: ...

    async def max_collab_worker_no(self, *, run_id: str) -> int: ...

    async def collab_worker_exists(self, *, run_id: str, worker_no: int) -> bool: ...

    async def insert_collab_turn(
        self,
        *,
        run_id: str,
        round_no: int,
        worker_no: int,
        kind: str,
        content: dict[str, object],
        evidence: dict[str, object],
        usage: dict[str, object],
        trace_id: str,
    ) -> bool: ...

    async def list_collab_runs(self, *, task_id: str) -> list[dict[str, Any]]: ...


class TaskCollabRepo(TaskRepo, CollabLedgerRepo, Protocol):
    """任务主链 + 协作账本的组合端口(拓扑配置面与协作用例共用同一会话)。"""


class CollabBotResolver(Protocol):
    """协作 Bot 运行时解析(组合根注入,task 用例零 bot 域依赖)。
    返回 None = 不存在/停用/创建者不可用(同形拒绝)。"""

    async def resolve(self, *, tenant_id: str, bot_key: str) -> dict[str, object] | None: ...


class GraphConfirmRepo(Protocol):
    """图内确认与检查点存取端口(graph-checkpoint;组合根注入)。
    检查点 blob 对用例层不透明(存取转发);确认行是任务域伴生账本。"""

    async def put_checkpoint(
        self,
        *,
        tenant_id: str,
        thread_id: str,
        checkpoint_ns: str,
        kind: str,
        checkpoint_id: str | None,
        task_id: str,
        step_id: str,
        payload_type: str,
        payload: bytes,
    ) -> str: ...

    async def latest_checkpoint(
        self, *, tenant_id: str, thread_id: str, checkpoint_ns: str
    ) -> dict[str, Any] | None: ...

    async def checkpoint_writes(
        self, *, tenant_id: str, thread_id: str, checkpoint_ns: str, checkpoint_id: str
    ) -> list[dict[str, Any]]: ...

    async def delete_thread(self, *, tenant_id: str, thread_id: str) -> int: ...

    async def insert_graph_confirm(
        self,
        *,
        tenant_id: str,
        task_id: str,
        step_id: str,
        confirm_id: str,
        tool_name: str,
        summary: str,
        thread_id: str,
        ttl_minutes: int,
    ) -> None: ...

    async def get_graph_confirm(
        self, *, tenant_id: str, confirm_id: str
    ) -> dict[str, Any] | None: ...

    async def latest_decided_confirm_for_step(
        self, *, task_id: str, step_id: str
    ) -> dict[str, Any] | None: ...

    async def decide_graph_confirm(
        self, *, tenant_id: str, confirm_id: str, to_status: str, decided_by: str
    ) -> dict[str, Any] | None: ...

    async def expire_stale_graph_confirms(self) -> list[dict[str, Any]]: ...

    async def pending_confirms_for_task(self, *, task_id: str) -> list[dict[str, Any]]: ...

    async def task_event(self, *, task_id: str, event: dict[str, object]) -> None: ...


class TaskRunGateway(Protocol):
    """编排回调网关(agent 面 /internal/task-run);不可达返回 None。"""

    async def run_task(self, payload: dict[str, object]) -> dict[str, object] | None: ...


@dataclass(frozen=True)
class StagnationVerdict:
    """单次停滞判读结论(judge 端点产出;端口返回 None=判读不可用)。"""

    verdict: str  # stagnant | progressing
    reason: str


class StagnationJudge(Protocol):
    """停滞判读端口(实现侧=agent 判读端点回调;api 不直连 LLM)。

    同一滞留段的判读去重由巡检用例的事件标记保证,端口实现无需幂等。"""

    async def judge(
        self, *, goal: str, events_tail: list[dict[str, object]], stale_sec: int
    ) -> StagnationVerdict | None: ...

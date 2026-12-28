"""audit 域端口,以 typing.Protocol 隔离用例层与存储实现。

AuditRepo 镜像 AuditRepository 公开方法 + commit/rollback;
service 仅持本端口,不触碰 session(chat/feedback 同一反转范式)。
"""

from datetime import datetime
from typing import Protocol


class AuditRepo(Protocol):
    """audit 查询持久化端口。全部为只读查询 + 事务原语。"""

    async def user_has_scope_all(self, *, user_id: str) -> bool:
        """角色集含 data_scope=ALL 即 True(行级可见性判定,同款口径)。"""
        ...

    async def workload_tenant_ids(self, *, user_id: str) -> list[str]:
        """返回普通用户所属租户,供负载分析限制样本范围。"""
        ...

    async def workload_sample_metadata(
        self,
        *,
        datasource_key: str,
        start_time: datetime,
        end_time: datetime,
        all_tenants: bool,
        tenant_ids: list[str] | None,
    ) -> list[dict[str, object]]:
        """先取样本标识与 SQL 编码大小,避免超限时读取完整 SQL。"""
        ...

    async def workload_samples(
        self,
        *,
        ids: list[str],
        datasource_key: str,
        start_time: datetime,
        end_time: datetime,
        all_tenants: bool,
        tenant_ids: list[str] | None,
    ) -> list[dict[str, object]]:
        """按元数据顺序读取完整 SQL,并再次应用相同范围条件。"""
        ...

    async def sql_page(
        self,
        *,
        vis_user_id: str | None,
        trace_id: str | None,
        user_id: str | None,
        tenant_id: str | None,
        verdict: str | None,
        start_time: datetime | None,
        end_time: datetime | None,
        page: int,
        size: int,
    ) -> tuple[int, list[dict[str, object]]]:
        """SQL 审计分页(total, rows);vis_user_id 非 None 强制本人(行级可见性)。"""
        ...

    async def sql_detail(self, *, audit_id: str) -> dict[str, object] | None:
        """单条详情(完整 sql_text);不存在返回 None。"""
        ...

    async def oper_page(
        self,
        *,
        vis_user_id: str | None,
        action: str | None,
        user_id: str | None,
        start_time: datetime | None,
        end_time: datetime | None,
        page: int,
        size: int,
    ) -> tuple[int, list[dict[str, object]]]:
        """操作日志分页(total, rows);vis_user_id 非 None 强制本人。"""
        ...

    async def commit(self) -> None: ...
    async def rollback(self) -> None: ...

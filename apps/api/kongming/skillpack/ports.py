"""skillpack 域端口,以 typing.Protocol 隔离用例层与存储/依赖实现。

SkillPackRepo 镜像 SqlSkillPackRepo 公开方法 + commit;service 仅持
端口,不触碰 session、不 import sqlalchemy(与 feedback 域同一反转范式)。
"""

from typing import Any, Protocol


class PackExistsError(Exception):
    """(tenant_id, pack_key, version) 唯一冲突(仓储 IntegrityError 的
    域翻译;service 捕获后转 422 校验错误)。"""


class SkillPackRepo(Protocol):
    """技能包与绑定存取端口。"""

    async def commit(self) -> None: ...

    async def insert_pack(
        self,
        *,
        tenant_id: str,
        pack_key: str,
        name: str,
        version: str,
        description: str,
        content: dict[str, Any],
    ) -> str:
        """新建 ACTIVE 包,返回包 id;(tenant_id, pack_key, version) 重复
        抛 PackExistsError(实现层 IntegrityError 已翻译)。"""
        ...

    async def get_pack(self, *, pack_id: str, tenant_id: str) -> dict[str, Any] | None:
        """按 id+租户取包(content 已反序列化);不命中 None。"""
        ...

    async def list_packs(self, *, tenant_id: str) -> list[dict[str, Any]]: ...

    async def update_pack(self, *, pack_id: str, tenant_id: str, status: str) -> bool:
        """状态迁移(启停/退役);命中返回 True(提交语义在调用方)。"""
        ...

    async def set_binding(self, *, pack_id: str, datasource_key: str, enabled: bool) -> None:
        """(pack, datasource) 绑定启停,不存在则创建(upsert)。"""
        ...

    async def list_bindings(self, *, pack_id: str) -> list[dict[str, Any]]: ...

    async def load_enabled(self, *, tenant_id: str, datasource_key: str) -> list[dict[str, Any]]:
        """(租户, 数据源) 全部 enabled 包行(投影加载)。"""
        ...


class MetricRegistry(Protocol):
    """指标注册表窄端口(实现=semantic 域仓储;service 不 import semantic)。"""

    async def list_metrics(self, *, tenant_id: str, datasource_key: str) -> list[dict[str, Any]]:
        """数据源已注册指标行(冲突判定比对用;含 metric_name/定义)。"""
        ...

    async def upsert_metric(
        self, *, tenant_id: str, datasource_key: str, metric: dict[str, Any]
    ) -> str:
        """按 (租户, 数据源, metric_name) upsert,返回指标行 id。"""
        ...


class OperLogger(Protocol):
    """操作日志窄端口(实现=sys 操作日志仓储)。"""

    async def add(
        self,
        user_id: str | None,
        action: str,
        target: str | None,
        detail: dict[str, object],
    ) -> None: ...

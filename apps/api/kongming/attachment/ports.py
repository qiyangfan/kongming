"""attachment 用例所需的存储、租户和事务端口。"""

from __future__ import annotations

from typing import Protocol


class AttachmentRepo(Protocol):
    """附件元数据与文件的存取接口。"""

    async def insert(
        self,
        *,
        tenant_id: str,
        user_id: str,
        filename: str,
        mime: str,
        size_bytes: int,
    ) -> str: ...

    async def write_file(self, att_id: str, mime: str, data: bytes) -> None: ...

    async def delete_file(self, att_id: str, mime: str) -> None: ...

    async def find_owned(
        self, *, att_id: str, tenant_id: str, user_id: str
    ) -> dict[str, object] | None: ...

    async def consume_and_read(
        self, *, att_id: str, tenant_id: str
    ) -> tuple[dict[str, object], bytes] | None: ...


class AttachmentTenantResolver(Protocol):
    """附件用例可查询用户已绑定租户。"""

    async def resolve_tenant_id(self, *, user_id: str, tenant_key: str | None) -> str | None: ...

    async def bound_tenant_id(self, *, user_id: str, tenant_key: str) -> str | None: ...


class AttachmentUnitOfWork(Protocol):
    """附件用例提交关联的元数据和审计记录。"""

    async def commit(self) -> None: ...

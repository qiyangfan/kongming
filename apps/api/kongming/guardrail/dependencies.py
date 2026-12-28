"""guardrail 组合面:服务装配工厂(端点/跨域适配器共用;领域纯净见 020)。

工厂不住 repository(repository 层不得反向 import service)也不住
service(领域模块零框架依赖);本模块是唯一的框架感知装配点。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from kongming.guardrail.repository import SqlGuardrailAuditWriter, SqlGuardrailRepo
from kongming.guardrail.service import GuardrailService


def open_guardrail_service(s: AsyncSession) -> GuardrailService:
    """装配 GuardrailService 的单点工厂:九处调用点共用,新增构造参数只改这里。"""
    return GuardrailService(SqlGuardrailRepo(s), SqlGuardrailAuditWriter())

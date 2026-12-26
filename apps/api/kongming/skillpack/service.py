"""skillpack 用例:CRUD/启停/投影加载;metrics 冲突拒绝启用。

启停口径(指标注册闭环):启用含 metrics 的包时,先与数据源已注册指标
做冲突判定(同名同定义放行,同名不同定义拒绝),冲突全量拒绝后逐个
upsert(enabled=true);停用/退役时,包内全部指标同步 upsert 置
enabled=false——包不再是可用来源,其注册指标不应残留在召回里。
"""

from __future__ import annotations

from typing import Any

from kongming.skillpack import models as sp
from kongming.skillpack.ports import (
    MetricRegistry,
    OperLogger,
    PackExistsError,
    SkillPackRepo,
)


class SkillPackNotFound(Exception):
    pass


class MetricConflictError(Exception):
    def __init__(self, names: list[str]) -> None:
        self.names = names
        super().__init__(f"metric_name 冲突: {', '.join(names)}")


class SkillPackService:
    def __init__(
        self,
        repo: SkillPackRepo,
        *,
        registry: MetricRegistry | None = None,
        oper: OperLogger | None = None,
    ) -> None:
        self._repo = repo
        self._registry = registry
        self._oper = oper

    async def create(
        self,
        *,
        user_id: str,
        tenant_id: str,
        pack_key: str,
        name: str,
        version: str,
        description: str,
        content_raw: dict[str, Any],
    ) -> str:
        err = sp.validate_manifest(pack_key, name, version)
        if err:
            raise ValueError(err)
        content = sp.parse_content(content_raw)
        payload = {
            "glossary": [g.__dict__ for g in content.glossary],
            "fewshots": [f.__dict__ for f in content.fewshots],
            "persona": content.persona,
            "metrics": [m.__dict__ for m in content.metrics],
        }
        try:
            pid = await self._repo.insert_pack(
                tenant_id=tenant_id,
                pack_key=pack_key,
                name=name,
                version=version,
                description=description,
                content=payload,
            )
            await self._repo.commit()
        except PackExistsError as e:
            # 重复创建转域校验错误(422)
            raise ValueError("pack_key+version 已存在") from e
        if self._oper is not None:
            await self._oper.add(
                user_id=user_id,
                action="skillpack.create",
                target=pid,
                detail={"pack_key": pack_key},
            )
            await self._repo.commit()
        return pid

    async def get(self, *, pack_id: str, tenant_id: str) -> dict[str, Any]:
        row = await self._repo.get_pack(pack_id=pack_id, tenant_id=tenant_id)
        if row is None:
            raise SkillPackNotFound(pack_id)
        row["bindings"] = await self._repo.list_bindings(pack_id=pack_id)
        return row

    async def list(self, *, tenant_id: str) -> list[dict[str, Any]]:
        return await self._repo.list_packs(tenant_id=tenant_id)

    async def retire(self, *, user_id: str, pack_id: str, tenant_id: str) -> None:
        """退役包:状态置 RETIRED,包内注册指标同事务全部置 disabled
        (口径见模块 docstring)。"""
        row = await self._repo.get_pack(pack_id=pack_id, tenant_id=tenant_id)
        if row is None:
            raise SkillPackNotFound(pack_id)
        ok = await self._repo.update_pack(pack_id=pack_id, tenant_id=tenant_id, status="RETIRED")
        if not ok:
            raise SkillPackNotFound(pack_id)
        content = sp.parse_content(row.get("content") or {})
        if content.metrics and self._registry is not None:
            # 包不绑定单一数据源(绑定在 skill_pack_binding 表);
            # 指标按数据源注册,须逐个绑定数据源停用其包内指标。
            bindings = await self._repo.list_bindings(pack_id=pack_id)
            for binding in bindings:
                if not binding.get("enabled"):
                    continue
                ds_key = str(binding["datasource_key"])
                for metric in content.metrics:
                    await self._registry.upsert_metric(
                        tenant_id=tenant_id,
                        datasource_key=ds_key,
                        metric={
                            "metric_name": metric.metric_name,
                            "sql_template": metric.sql_template,
                            "business_terms": metric.business_terms,
                            "enabled": False,
                        },
                    )
        await self._repo.commit()
        if self._oper is not None:
            await self._oper.add(
                user_id=user_id, action="skillpack.retire", target=pack_id, detail={}
            )
            await self._repo.commit()

    async def set_enabled(
        self,
        *,
        user_id: str,
        pack_id: str,
        tenant_id: str,
        datasource_key: str,
        enabled: bool,
    ) -> None:
        """启停 (pack, datasource)。启用含 metrics 时先做冲突检测,冲突则整体失败;
        停用时包内指标同步置 disabled(口径见模块 docstring)。"""
        row = await self._repo.get_pack(pack_id=pack_id, tenant_id=tenant_id)
        if row is None:
            raise SkillPackNotFound(pack_id)
        content = sp.parse_content(row.get("content") or {})
        if enabled and content.metrics:
            if self._registry is None:
                raise MetricConflictError([m.metric_name for m in content.metrics])
            existing = await self._registry.list_metrics(
                tenant_id=tenant_id, datasource_key=datasource_key
            )
            # existing 可为名称列表或完整行;同名同定义放行(重启用幂等)
            conflicts = sp.metric_name_conflicts(content.metrics, existing)
            if conflicts:
                raise MetricConflictError(conflicts)
            for metric in content.metrics:
                await self._registry.upsert_metric(
                    tenant_id=tenant_id,
                    datasource_key=datasource_key,
                    metric={
                        "metric_name": metric.metric_name,
                        "sql_template": metric.sql_template,
                        "business_terms": metric.business_terms,
                        "enabled": True,
                    },
                )
        elif not enabled and content.metrics and self._registry is not None:
            for metric in content.metrics:
                await self._registry.upsert_metric(
                    tenant_id=tenant_id,
                    datasource_key=datasource_key,
                    metric={
                        "metric_name": metric.metric_name,
                        "sql_template": metric.sql_template,
                        "business_terms": metric.business_terms,
                        "enabled": False,
                    },
                )
        await self._repo.set_binding(
            pack_id=pack_id, datasource_key=datasource_key, enabled=enabled
        )
        await self._repo.commit()
        if self._oper is not None:
            await self._oper.add(
                user_id=user_id,
                action="skillpack.bind",
                target=pack_id,
                detail={"datasource_key": datasource_key, "enabled": enabled},
            )
            await self._repo.commit()

    async def projection(self, *, tenant_id: str, datasource_key: str) -> sp.SkillProjection:
        """(租户, 数据源) enabled 包合并投影;零包=空段。"""
        rows = await self._repo.load_enabled(tenant_id=tenant_id, datasource_key=datasource_key)
        packs = [sp.parse_content(r.get("content") or {}) for r in rows]
        return sp.build_projection(packs)

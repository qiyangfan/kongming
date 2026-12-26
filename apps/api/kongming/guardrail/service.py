"""guardrail 用例编排:三层护栏判定 + 配置合并 + fail-closed 收敛。

零框架纪律:不 import fastapi/sqlalchemy/redis;SQL 全在 repository。
fail-closed 铁律(spec):判定不确定(引擎异常/配置读失败)一律按拦截从严,
护栏自身故障永不成为绕过面、永不裸 500。
"""

import logging
from dataclasses import dataclass, field

from kongming.guardrail.models import (
    MASKERS,
    GuardrailHit,
    RuleConfig,
    evaluate_text,
)
from kongming.guardrail.policy_scope import get_policy_scope
from kongming.guardrail.ports import GuardrailAuditWriter, GuardrailConfigStore
from kongming.guardrail.rules import REGISTRY

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class InputVerdict:
    """输入护栏判定结果:blocked 即拦截;processed 为脱敏后文本序列。"""

    blocked: bool
    processed: list[str]  # 与输入 texts 同序(脱敏后)
    hits: list[GuardrailHit] = field(default_factory=list[GuardrailHit])


@dataclass(frozen=True)
class RuleView:
    """规则清单合并视图的单行(注册表缺省 + 库覆盖),供管理台展示。"""

    name: str
    guardrail_type: str
    action: str
    description: str
    enabled: bool
    threshold: int | None
    overridden: bool  # 是否有库覆盖行
    maskable: bool  # 有脱敏器(仅此类规则允许 action=masked)


class RuleNotFound(Exception):
    """规则名在注册表中不存在。"""

    def __init__(self, name: str) -> None:
        super().__init__(f"rule not found: {name}")
        self.name = name


class RuleNotApplicable(Exception):
    """覆盖项与规则类型不匹配(threshold 仅 tool_intent,masked 仅脱敏规则)。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class GuardrailService:
    def __init__(
        self,
        config_store: GuardrailConfigStore,
        audit_writer: GuardrailAuditWriter,
    ) -> None:
        self._configs_store = config_store
        self._audit = audit_writer

    async def _configs(self, tenant_id: str) -> list[RuleConfig]:
        """注册表 + 库覆盖合并视图;库读失败 fail-closed=按注册表缺省从严。

        managed 时再经共享策略包作用域过滤:包引用非法会抛错,由各判定
        路径的 fail-closed 分支收敛为拦截/安全替换。
        """
        try:
            overrides = await self._configs_store.list_overrides()
        except Exception:
            log.exception("护栏配置读取失败,fail-closed 按注册表缺省从严")
            overrides = {}
        out: list[RuleConfig] = []
        for rule in REGISTRY:
            ov = overrides.get(rule.name, {})
            enabled = ov.get("enabled", rule.enabled)
            action = ov.get("action") or rule.action
            threshold = ov.get("threshold", rule.threshold)
            out.append(
                RuleConfig(
                    rule=rule,
                    enabled=bool(enabled),
                    action=action,
                    threshold=threshold,
                )
            )
        scope = get_policy_scope()
        if scope is not None:
            names = await scope.rule_names_for_tenant(tenant_id)
            if names is not None:
                out = [cfg for cfg in out if cfg.rule.name in names]
        return out

    async def _record_hits(
        self,
        *,
        trace_id: str,
        user_id: str | None,
        tenant_id: str,
        gtype: str,
        hits: list[GuardrailHit],
    ) -> None:
        for h in hits:
            await self._audit.record(
                trace_id=trace_id,
                user_id=user_id,
                tenant_id=tenant_id,
                guardrail_type=gtype,
                rule_name=h.rule_name,
                action=h.action,
                content_digest=h.digest,
            )

    async def _fail_closed(
        self,
        *,
        trace_id: str,
        user_id: str | None,
        tenant_id: str,
        gtype: str,
        digest: str,
    ) -> GuardrailHit:
        """fail-closed 故障落审计并返回拦截命中(四处故障路径共用的收敛点)。"""
        hit = GuardrailHit(rule_name="__fail_closed__", action="blocked", digest=digest)
        await self._record_hits(
            trace_id=trace_id,
            user_id=user_id,
            tenant_id=tenant_id,
            gtype=gtype,
            hits=[hit],
        )
        return hit

    async def evaluate_input(
        self,
        *,
        trace_id: str,
        user_id: str | None,
        tenant_id: str,
        texts: list[str],
    ) -> InputVerdict:
        """输入护栏:任一文本命中 blocked 即整体拦截;masked 逐条脱敏。"""
        try:
            configs = await self._configs(tenant_id)
            processed: list[str] = []
            all_hits: list[GuardrailHit] = []
            blocked = False
            for t in texts:
                new_text, hits = evaluate_text(t, configs, "input")
                processed.append(new_text)
                all_hits.extend(hits)
                if any(h.action == "blocked" for h in hits):
                    blocked = True
        except Exception:
            # fail-closed:引擎异常按拦截(spec)
            log.exception("输入护栏判定异常,fail-closed 拦截 trace_id=%s", trace_id)
            hit = await self._fail_closed(
                trace_id=trace_id,
                user_id=user_id,
                tenant_id=tenant_id,
                gtype="input",
                digest="输入护栏判定异常(fail-closed)",
            )
            return InputVerdict(blocked=True, processed=texts, hits=[hit])
        await self._record_hits(
            trace_id=trace_id,
            user_id=user_id,
            tenant_id=tenant_id,
            gtype="input",
            hits=all_hits,
        )
        return InputVerdict(blocked=blocked, processed=processed, hits=all_hits)

    async def evaluate_outputs(
        self,
        *,
        trace_id: str,
        user_id: str | None,
        tenant_id: str,
        texts: list[str],
        safe_replacement: str,
    ) -> list[str]:
        """输出护栏(批量,单次配置读):blocked → 替换安全文案;masked → 脱敏;
        零命中原文。fail-closed:判定异常全部替换安全文案。"""
        try:
            configs = await self._configs(tenant_id)
        except Exception:
            log.exception("输出护栏配置异常,fail-closed 替换 trace_id=%s", trace_id)
            # fail-closed 故障落审计(spec「故障事件落审计」字面立约)
            await self._fail_closed(
                trace_id=trace_id,
                user_id=user_id,
                tenant_id=tenant_id,
                gtype="output",
                digest="输出护栏配置异常(fail-closed 替换)",
            )
            return [safe_replacement if t.strip() else t for t in texts]
        out: list[str] = []
        for text in texts:
            if not text.strip():
                out.append(text)
                continue
            try:
                new_text, hits = evaluate_text(text, configs, "output")
            except Exception:
                log.exception("输出护栏判定异常,fail-closed 替换 trace_id=%s", trace_id)
                await self._fail_closed(
                    trace_id=trace_id,
                    user_id=user_id,
                    tenant_id=tenant_id,
                    gtype="output",
                    digest="输出护栏判定异常(fail-closed 替换)",
                )
                out.append(safe_replacement)
                continue
            await self._record_hits(
                trace_id=trace_id,
                user_id=user_id,
                tenant_id=tenant_id,
                gtype="output",
                hits=hits,
            )
            if any(h.action == "blocked" for h in hits):
                out.append(safe_replacement)
            else:
                out.append(new_text)
        return out

    async def list_rules(self) -> list[RuleView]:
        """规则清单视图:注册表 + 库覆盖合并,供管理台展示与更新前参照。"""
        overrides = await self._configs_store.list_overrides()
        items: list[RuleView] = []
        for rule in REGISTRY:
            ov = overrides.get(rule.name)
            items.append(
                RuleView(
                    name=rule.name,
                    guardrail_type=rule.guardrail_type,
                    action=str((ov or {}).get("action") or rule.action),
                    description=rule.description,
                    enabled=bool((ov or {}).get("enabled", rule.enabled)),
                    threshold=(ov or {}).get("threshold", rule.threshold),
                    overridden=ov is not None,
                    maskable=rule.name in MASKERS,
                )
            )
        return items

    async def update_rule(
        self,
        *,
        rule_name: str,
        enabled: bool,
        action: str | None,
        threshold: int | None,
        updated_by: str,
    ) -> None:
        """校验覆盖合法性后落库;不合法直接 4xx,由路由转 HTTP 语义。"""
        rule = next((r for r in REGISTRY if r.name == rule_name), None)
        if rule is None:
            raise RuleNotFound(rule_name)
        # 覆盖合法性——threshold 仅 tool_intent 类;action=masked 仅有脱敏器规则
        if threshold is not None and rule.guardrail_type != "tool_intent":
            raise RuleNotApplicable("THRESHOLD_NOT_APPLICABLE")
        if action == "masked" and rule.name not in MASKERS:
            raise RuleNotApplicable("MASK_NOT_APPLICABLE")
        await self._configs_store.upsert_override(
            rule_name=rule_name,
            enabled=enabled,
            action=action,
            threshold=threshold,
            updated_by=updated_by,
        )

    async def review_tool_intent(
        self,
        *,
        trace_id: str,
        user_id: str,
        tenant_id: str,
        tool_write: bool,
        write_attempts: int,
    ) -> bool:
        """在 JSON Schema 参数校验前检查当前 trace 的写工具调用数；超过上限即拒绝。"""
        if not tool_write:
            return True
        try:
            configs = await self._configs(tenant_id)
            cfg = next((c for c in configs if c.rule.name == "write_burst"), None)
            threshold = cfg.threshold if cfg and cfg.threshold is not None else 1
            enabled = cfg.enabled if cfg else True
            if enabled and write_attempts >= threshold:
                await self._record_hits(
                    trace_id=trace_id,
                    user_id=user_id,
                    tenant_id=tenant_id,
                    gtype="tool_intent",
                    hits=[
                        GuardrailHit(
                            rule_name="write_burst",
                            action="blocked",
                            digest=(
                                f"同 trace 写工具调用第 {write_attempts + 1} 次"
                                f"超阈值 {threshold}(fail-closed 口径拦截)"
                            ),
                        )
                    ],
                )
                return False
        except Exception:
            log.exception("意图审核异常,fail-closed 拒绝 trace_id=%s", trace_id)
            await self._fail_closed(
                trace_id=trace_id,
                user_id=user_id,
                tenant_id=tenant_id,
                gtype="tool_intent",
                digest="意图审核异常(fail-closed 拒绝)",
            )
            return False
        else:
            return True

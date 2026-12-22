# Proposal

## Why

孔明双面已从 PyPI 消费 liannu 2.0.0 并保留 shadow 灰度(integrate-liannu-v2);连弩 3.0.0 已发布(JSON 契约主版本不变、冻结语料逐字节不变),按依赖处置口径应升级。升级实测暴露 liannu 3.0.0 Python 门面的发布缺陷(guard 成功路径按过期 `status` 判据误抛 `BlockedError`,计划改经异常 `.report` 携带)——既有测试全部走 Fake 注入,真引擎契约无测试兜底,该缺陷在门禁全绿下静默存活。本变更完成 3.0.0 收口:计划契约适配、真引擎契约测试、判定权威切换(shadow→primary),把「接入」本体做完。

## What Changes

- 双面依赖 pin `liannu==2.0.0` → `liannu==3.0.0`(uv.lock 同步;基座全量门禁绿)。
- api `sqlfw/guard.py` 判定结果校验与 datascope 前置闸适配 plan/1 计划契约(`plan_version`/`params`,不再依赖 `status` 字段),并兼容 liannu 3.0.0 门面缺陷的异常携带形态(上游修复发布后自然走直返形态)。
- 测试补真引擎契约冒烟(此前 Fake 注入测不到序列化漂移)与双面默认模式钉子。
- 双面默认模式 shadow → primary:安全引擎成为权威判定面,内置 SQLGlot 路径降为降级回退;`config.py`/`settings.py`/`.env.example` 同步;shadow 观测形态保留为配置选项。
- 上游 liannu 仓同步修复门面缺陷(+门面回归测试与 CHANGELOG),发布 3.0.1 待 owner 授权后孔明升 pin 并移除缺陷兼容分支。

## Capabilities

- `sql-execution`:新增「安全引擎权威判定」要求(权威面、请求级降级、启动降级不阻断)。
- `datascope`:新增「行级过滤可注入性前置闸」要求(引擎确认可注入、不可注入 fail-closed、异常降级内置改写;产物仍由既有改写器生成)。

## Impact

- `apps/api/kongming/sqlfw/`(guard.py/liannu_policy.py 文案)、`apps/api/kongming/config.py`、`apps/agent/kongming_agent/sqlguard.py`、`apps/agent/kongming_agent/settings.py`、`.env.example`、双面 pyproject + uv.lock。
- 上游 `/Users/solvela/workspace/longzhong/liannu`:`python/liannu/__init__.py`、`python/tests/test_guard.py`、`CHANGELOG.md`(独立仓库变更,不经本仓门禁)。
- 契约管线无变更(OpenAPI 零漂移);无 schema 变更;信任边界不变(引擎仍纯进程内计算,ADR-002/ADR-017 定位不变)。

## Non-goals

- 不做列级权限与脱敏(column_rules/release/catalog)的产品化接入:引擎能力就绪但孔明 SQL 面无承接面(无策略配置模型/无改写器分支/无 UI),需独立立项(含数据源策略存储与契约设计)。
- 不让引擎计划接管 datascope 最终 SQL 产线:沿用 integrate-liannu-v2 决策,`km_ds_N` 绑定参数与 SQLGlot 改写器契约保留,引擎仅作前置闸;主/内置产物逐字节一致由既有测试锁定。
- 不开放非 PG 方言:datasource 规格仍 PG-only(ADR-001),多方言是未来假设。
- 不接 advisory/lineage/profile/workload 理解面到产品或 eval(登记为后续立项候选)。
- 不移除内置 SQLGlot 路径与基线回放资产(降级回退与语料回放门禁继续承载)。
- 不在本变更内发布 liannu 3.0.1:对外发布按连弩仓发布授权流程,须 owner 逐次授权。

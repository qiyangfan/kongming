# Proposal

## Why

Kongming 目前固定使用仓库内 Liannu 0.2 的解析产物接口，而独立 Liannu 项目已完成 2.0 并改为 `Engine.check` / `Engine.guard` 契约。先在本地接通并验证新 Python API，确认 PostgreSQL 防火墙与绑定参数改写保持现有行为，再决定何时切换到已发布依赖。

## What Changes

- API 与 Agent 面迁移到 Liannu 2.0 Python API，保留现有 builtin/shadow/primary 模式与故障回退。
- API 为 Liannu 2.0 提供 Kongming 策略，并由 `Engine.guard` 验证数据范围过滤可安全应用；最终 SQL 与 `km_ds_N` 绑定参数继续由既有 SQLGlot 改写器生成。
- 两个应用在本地开发中使用同工作区的 Liannu 2.0 源码；不执行发布。
- 修订 ADR-017，记录新调用契约及继续保留的 SQLGlot 职责。

## Capabilities

无新增或修改的行为需求：本变更是实现与依赖迁移，SQL 放行、拒绝、数据范围改写和执行结果契约保持不变。`.openspec.yaml` 声明 `skip_specs: true`。

## Impact

- `apps/api`、`apps/agent` 的 SQL 安全适配、依赖声明与锁文件。
- Kongming SQL 安全适配测试及 ADR-017。
- 本地联调依赖 `/Users/solvela/workspace/longzhong/liannu`；此本地来源仅用于当前源码联调。

## Non-goals

- 不发布 Liannu，不推送或部署 Kongming。
- 不更改 SQL 防火墙、租户 schema 边界、数据范围授权或审计语义。
- 不移除 SQLGlot；其内置回退与非 Liannu SQL 结构处理继续保留。

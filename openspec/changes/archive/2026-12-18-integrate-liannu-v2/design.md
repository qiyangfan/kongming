# Design

## Context

See `proposal.md` for motivation. API 与 Agent 目前都调用旧 `parse()` / 解析产物接口；2.0 改为可复用 `Engine`、逐次传入 `Policy` 的接口。Kongming 仍须保留双进程信任边界、SQLGlot 内置权威回退及现有影子观测。

## Goals / Non-Goals

**Goals:**

- 在 API 与 Agent 中直接使用 Liannu 2.0 Python binding。
- 让 API 通过显式策略映射现有只读根、危险函数、保留表和 schema 范围。
- 让行级过滤继续使用命名绑定参数，并由引擎验证改写结果。
- 在默认 shadow 模式下保持内置 SQLGlot 判定为权威。

**Non-Goals:**

- 改动租户授权、行级范围计算、审计或 SQL 执行结果契约。
- 将 Liannu 改为独立进程或让 Agent 获得数据库依赖。
- 删除 SQLGlot 回退路径或数据范围列探测。

## Decisions

1. **进程内 Python API。** Kongming 已在每条 SQL 的安全路径中调用本地 Python 包；`Engine.check` 与 `Engine.guard` 不引入进程通信，也符合 ADR-002 的信任边界和 ADR-017 的纯计算定位。Modou 的调用方式不同，见其自身变更设计：它把检查作为可选 CLI 工具接入优化入口。
2. **本地策略由 API SQL 安全模块组装。** 通过 Liannu 2.0 `Policy` 显式传入 Kongming 的保留表、保留 schema、危险函数及请求级允许 schema。关闭通用方言默认项，避免无意扩大现有判定范围；Liannu 仍强制只读根与语句结构规则。
3. **影子期继续以 SQLGlot 为权威。** API 的 `Guarded` 将 2.0 报告归一为现有 `Verdict`；影子差异沿用现有观测。primary 模式下异常请求级回退内置实现。Agent 的新引擎判定同样通过现有 shadow/primary 开关接入。
4. **过滤仍在 API 控制面执行。** API 将 `USER_EQ` / `DEPT_IN` 映射到 `Engine.guard` 的 `column:eq` / `column:in:n`，用 2.0 guard 确认规则允许且能注入。最终 SQL 与 `km_ds_N` 参数仍由既有 SQLGlot 改写器生成，保留已存在的 SQL 输出与绑定名契约；主表定位和 UUID 列探测也继续走既有 SQLGlot / 数据库路径。
5. **本地源码依赖用于本次联调。** 两个应用的 uv source 指向同工作区 Liannu 2.0 checkout，锁文件保持可复现的相对路径。正式发布前需要由后续变更切换到已发布版本与构建来源。

## Risks / Trade-offs

- [新解析器与旧解析器对边缘 SQL 的分类可能不同] → 默认维持 shadow 模式，保留差异观测；执行行为由内置实现决定。
- [本地相对路径依赖要求两个 checkout 按当前工作区布局存在] → 明确不把该状态视为可发布安装；发布前单独切换依赖来源并验证容器构建。
- [`Engine.guard` 与 SQLGlot 改写分别解析输入] → guard 负责放行/拒绝，最终改写沿用既有 SQLGlot 路径；测试参数命名、改写拒绝和故障回退。

## Migration Plan

1. 先更新 API 与 Agent 的契约测试，再接入 2.0 API 与本地源码依赖。
2. 默认模式维持 shadow，使用本地 wheel 运行 API、Agent 安全测试和手工 PostgreSQL 判定/改写冒烟。
3. 回滚时恢复两个应用对 Kongming 内置 `packages/liannu` 0.2 的依赖与锁文件；不需要数据迁移。

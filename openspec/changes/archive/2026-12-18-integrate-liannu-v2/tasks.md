# Tasks

## 1. 安全接口回归测试

- [x] 1.1 将 API 与 Agent 的引擎假件改为 Liannu 2.0 `Engine` / `Policy` / 报告契约，并验证 shadow、primary、异常回退和只读判定测试按预期失败
- [x] 1.2 为 API `Engine.guard` 的 USER_EQ / DEPT_IN 参数映射及拒绝结果补回归测试，并验证当前实现未满足契约

## 2. API 与 Agent 接线

- [x] 2.1 增加 API 策略构造与 Liannu 2.0 报告适配，接通 `Engine.check` / `Engine.guard`，并以 API SQL 安全及数据范围测试验证判定和 `ds_N` 绑定参数
- [x] 2.2 将 Agent 预检接到 Liannu 2.0 `Engine.check`，保留 builtin/shadow/primary 与故障回退，并以 Agent SQL guard 测试验证只读、语法错误和回退

## 3. 本地依赖与交接

- [x] 3.1 将 API、Agent 的 Liannu 依赖源与锁文件切到本地 2.0 checkout，修订 ADR-017，并验证两个应用均能导入 2.0 且启动自检通过
- [x] 3.2 用本地 Liannu 2.0 Python 绑定和 CLI 执行 PostgreSQL/MySQL PASS/BLOCKED/ERROR 与数据范围绑定参数冒烟，并运行 API/Agent 相关安全测试

## Workflow follow-up

- [x] 依赖发布后，单独把本地源码依赖切换为正式发布来源并验证独立 checkout 的安装与容器构建（2026-12-15 完成：切 PyPI 来源；独立 checkout 安装已验证；仓库暂无应用级 Dockerfile，容器构建随容器化立项）。
- 评审通过后归档此变更。

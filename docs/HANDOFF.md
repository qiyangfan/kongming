# HANDOFF — 孔明

> 记录下一棒需要的项目事实、常见坑和未完事项。代码行为以源码与 OpenSpec 为准；
> 逐题评测口径以 `apps/api/evals/README.md` 为准。

## 项目与本地环境

- `apps/api` 是持数据库连接和凭证的控制面；`apps/agent` 是无数据库凭证的执行面；
  `apps/web` 和 `apps/admin` 是两个独立 SPA。启动命令、信任边界和常规门禁见根目录
  `AGENTS.md`。
- 本地 PostgreSQL/Redis 使用 `~/workspace/env`，端口分别为 5432/6379。开发时不要跑
  `make up/down`，它们用于容器部署形态。API 与 Agent 测试共享测试库，必须串行运行。
- 工具版本由 `mise.toml` 管理。非交互 shell 找不到 `pnpm` 或 `openspec` 时，先检查
  mise shims 是否在 PATH。

## 关键边界与易踩点

- Agent 不得接收数据库凭证、配置或驱动；它通过 API 内部接口完成需要控制面权限的操作。
- API/Agent 测试使用 Redis db 15。Redis 有密码时，用真实密码设置 `KM_REDIS_URL`；本地
  PostgreSQL 若使用 trust 认证，错误密码测试与 CI 的 SCRAM 环境表现不同。
- SQLAlchemy async 经 greenlet 执行时，覆盖率配置要保留 `greenlet` 并发追踪，不能只按
  未覆盖行数判断代码是否无用。
- Agent 检查点只有“最新快照”接口返回 404 才表示没有记录；网络、其他 HTTP 状态、解析或
  解码失败必须让任务失败，不能转换为空快照。连接器和 MCP 外部写操作执行前先提交
  `EXECUTING`；恢复时不得自动重放，须先核实外部结果。
- 附件上传要校验 magic bytes；读取前核对用户与租户，再锁行并一次性消费、删除文件。
- 多租户问数不得从表名、列名或值形态推断单位和业务含义；按 SQL 返回值呈现，或使用有
  明确来源的系统派生值。
- Schema 变更新增 Alembic 迁移。迁移 0091 回退会把 `EXECUTING` 工具审计改成 `ERROR`；
  迁移 0092 回退会删除 `visibility_verified`，让未验证的历史 RAG 样本重新参与召回。

## Liannu

- API 与 Agent 均 pin `liannu==4.0.0`，各自的 `uv.lock` 独立维护。SQLGuard 保留 SQLGlot
  内置路径及 builtin/shadow/primary 模式；启动自检失败会降为 builtin，运行时判定失败按
  原有 SQLGuard 规则回退。API 的审计解释和 workload 接口错误会返回 503。接口使用面与
  版本回退说明见 `docs/adr/017-liannu-rust-core.md`。
- API 使用 `Engine.check`、`Engine.guard`、`Engine.interpret`、`Engine.workload` 和
  `self_check`；Agent 使用 `Engine.check` 和 `self_check`。CLI 与其他语言绑定不在这两个
  应用的调用路径内；Python 接口仍需单独核对。

## OpenSpec 与评测

- 时间口径与意图路由澄清可返回最多 4 条候选，每条不超过 240 字；异常候选会被丢弃，不影响
  原反问。Web 仅在当前页面保存选项，点击后按普通问句提交；选项不写入服务端历史，重新载入后
  不恢复。后续按真实反馈观察候选质量；若反问与按钮表达重复，再评估将反问改成引导语。
- 全仓评审修复记录在 `openspec/changes/archive/2026-12-28-full-repo-code-review-fixes/`。
- 评测题集、模型指纹、运行配方和逐题结论集中在 `apps/api/evals/README.md`。提示词、模型
  或题面变化会改变基线指纹，跨指纹结果不能直接判为回归。
- 文档实体索引不完整时先核对作业表，再按 `apps/api/scripts/enqueue_entity_jobs.py` 回填；
  文档结构链接和实体画像分别使用 `backfill_document_links.py` 与
  `backfill_document_profiles.py`。运行前确认租户、数据源和文档范围，不在检索路径加租户
  表名或字段名特判。

## 前端与接口契约

- 基础 UI 从 `packages/ui` 复用；样式遵循前端宪法与设计 token。共享标准件先改本仓，再运行
  `bash ../scripts/sync-frontend-standard.sh`。
- Web/Agent 的 API 类型由 OpenAPI 生成。API 路由或模型变化后运行 `make contracts`，并提交
  `contracts/openapi.json` 和生成类型。
- 用户端和 Admin 的权限展示只是前端过滤，实际授权由 API 负责。时间与日期范围工具复用
  `@kongming/api-client/datetime`、`@kongming/api-client/date-utils`；下载与错误响应复用
  `throwIfJsonError`、`downloadBlob`。

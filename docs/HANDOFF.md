# HANDOFF — 孔明

> 这里只记下一棒需要的项目事实、常见坑和未完成事项。代码行为以源码和
> OpenSpec 为准；逐题评测以 `apps/api/evals/README.md` 为准。

## 工作区与运行

- 项目由 `apps/api` 控制面、`apps/agent` 执行面、`apps/web` 用户端和
  `apps/admin` 管理台组成。控制面持有凭证与数据库连接；Agent 不得接收数据库
  凭证、配置或驱动。
- 本地 PostgreSQL 和 Redis 使用 `~/workspace/env` 环境栈，端口为 5432 和
  6379。开发时不要用 `make up/down`，它们用于容器部署形态。
- API、Agent、Web、Admin 的启动命令和项目约束见仓库根 `AGENTS.md`。工具版本由
  `mise.toml` 管理；非交互 shell 找不到 `pnpm` 或 `openspec` 时，先检查 mise
  shims 是否在 PATH。
- 全量门禁是 `make check`；Admin 单独跑 `make admin-check`。API 路由或模型变化后
  跑 `make contracts`，并提交 `contracts/openapi.json` 和生成的前端类型。

## 必须保持的边界

- 领域 `models`、`service` 通过 `Protocol` 端口隔离框架与存储实现；SQLAlchemy、
  FastAPI 等只放在适配层。跨域查询复用目标域的单一查询实现。
- Web 和 Agent 使用的 API 类型由 OpenAPI 生成，不要手写重复的字段类型。
- 多租户问数不从表名、列名或值形态猜单位和业务含义；按 SQL 返回值呈现，或使用
  明确的系统派生值。
- 附件上传校验文件 magic bytes；元数据与文件落盘后提交事务，提交失败会删掉
  文件。内部读取先核对用户和租户，再锁行消费并删除文件；读取是一次性的。
- Agent 检查点只把最新快照接口的 404 当作无记录。网络、其他 HTTP 状态、响应解析
  和解码失败都让任务失败，不能转成空快照或空待写入列表；写入失败仍按现有降级
  口径处理。
- 连接器和 MCP 的外部写操作在执行前提交 `EXECUTING` 状态。恢复时不得自动重放此类
  副作用，须先核实外部结果。

## 数据库与测试

- Schema 变化必须新增 Alembic 迁移；不要手工改生产库后再调整 `alembic_version`。
  升级前先核对目标库迁移状态，再运行
  `cd apps/api && uv run alembic upgrade head`。
- 迁移 0091 回退会把 `EXECUTING` 工具审计记录改成 `ERROR`；回退前确认没有待核实
  的外部操作。迁移 0092 回退会删除 `visibility_verified`，使未验证的历史 RAG
  样本重新参与召回。
- API 与 Agent 测试会写共享测试库，不能并行运行。API 测试使用 Redis db 15；Redis
  有密码时，用带真实密码的 `KM_REDIS_URL` 覆盖测试默认值。
- PostgreSQL 使用 trust 认证的本地环境无法通过“错误密码应认证失败”类测试；这是
  环境差异，CI 的 SCRAM 环境才覆盖该行为。
- SQLAlchemy async 经 greenlet 执行时，覆盖率配置必须保留 `greenlet` 并发追踪；
  不要只按未覆盖行数判断代码是否无用。

## 当前 OpenSpec

- `2026-12-23-clarify-clickable-options` 是在册提案，目标是让澄清反问返回结构化
  候选并由 Web 渲染为可点选项。实施前先读该 change 的 proposal、design、spec 和
  tasks，再按 OpenSpec 流程推进。
- 全仓评审修复的归档记录在
  `openspec/changes/archive/2026-12-28-full-repo-code-review-fixes/`。

## 评测与回填

- 评测题集、模型指纹、运行配方和逐题结论集中维护在
  `apps/api/evals/README.md`。提示词、模型或题面变化会改变基线指纹；跨指纹结果
  不能直接判为回归。
- 存量文档实体索引不完整时，先核对作业表，再按
  `apps/api/scripts/enqueue_entity_jobs.py` 的说明回填；不要在检索路径增加针对
  租户表名或字段名的特殊判断。
- 文档结构链接和实体画像回填脚本分别为
  `apps/api/scripts/backfill_document_links.py` 与
  `apps/api/scripts/backfill_document_profiles.py`。运行前确认目标租户、数据源和
  文档范围。

## 共享前端

- 基础 UI 从 `packages/ui` 复用；颜色、尺寸和圆角使用
  `apps/web/src/index.css` 的设计 token。共享标准件改动先改 Kongming，再运行
  `bash ../scripts/sync-frontend-standard.sh` 同步聚合目录。
- 用户可见时间格式使用 `@kongming/api-client/datetime`；日期范围请求用
  `@kongming/api-client/date-utils`。下载和错误响应处理复用 `packages/api-client`
  的 `throwIfJsonError`、`downloadBlob` 等函数。
- 用户端与 Admin 的权限展示只是前端过滤；实际授权由 API 负责。

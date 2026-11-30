# HANDOFF — 孔明(kongming)

> 四块:当前状态 / 下一步 / 开放决策项 / 验收记录;变更细节归 git log 与 OpenSpec 归档。

## 当前状态(2026-11-30)

- OpenSpec 当前无 active 提案;控制面 10 个 change、聊天断线重看/会话摘要、语音、
  文档实体图、多模态文档摄入等均已完成归档。
- 控制面 managed 消费:快照 RSA/JWKS kid、注册/心跳/健康、claim/ack 命令、产品事件、
  直连 LLM 非计费事件、只读投影;Keycloak 服务身份请求 `control:*`;身份缓存按版本
  单调应用,`tenant_key` 为作用域锚点;安全类快照缺失/验签失败/版本回退时受保护
  请求 503,控制面缺席按 last-known。管理台为独立 `apps/admin`(5174、
  `kongming-admin-web`、`/admin-auth/*`),`infra/admin/nginx.conf` 以首帧脚本
  sha256 白名单收口 CSP。
- 用量口径:`sys_llm_usage` 迁移 0078 增 `via`;`record_id` 行 ID 幂等;
  `control.llm_usage_report` 默认关闭,仅 `via=direct`、`status=SUCCESS` 且 token
  计量生成非计费 LLM 事件;agent 上报、bot 同步、API 实体抽取共用同一入队口径;
  失败/0-token 只留本地 `calls_error`。实体抽取补 usage/`via`;精排无 token 计量
  不进入事件。
- 聊天:`chat_turns`(0077)+ Redis Stream 重看 + `GET /chat/sessions/{sid}/stream`
  续读 + 启动崩溃收尾;刷新先重看,404/失败回落有界回查。`chat_session` 摘要
  (0079)按条数与估算 token 滚动生成,失败保旧值、版本 CAS 收口;显式 history 与
  persist=false 不注入。
- 语音:工具参数缺失/畸形回退听写原话;单值/单行结果不追加表格提示;断句阈值
  0.4、静默下限 2000ms;建立中挂断释放拨号锁。真机五项(播报后追问、挂断重拨、
  短句打断、单值播报、结果表滚动)已复测,未报新问题。
- 检索/文档:默认 28 + K8s 63 + 负例 12 共 103 个不同题面来源 103/103;K8s 检索
  0.810/0.651(跨文档 0.640/0.360),生产守 top-5;五格式回归 5/5;扫描件走异步
  导入(`pdf → pdftoppm → agent vision`),Tesseract 已从主链路/配置/镜像删除。
- 多模态导入:迁移 0080/0081 落 `document_import_jobs`/`document_pages`、文档页/块
  页字段与 `parser_version`;有界 worker 用 `FOR UPDATE SKIP LOCKED` 领取 QUEUED,
  `KM_DOC_IMPORT_CONCURRENCY` 限并发;源文件原子落盘、路径未就绪不可领取、启动
  RUNNING 收敛、空源 QUEUED 收敛、保留期清理完成。页级 `auto/visual` 路由、agent
  `vision-page` 严格 schema、布局感知分块/页块引用、content_hash 幂等、删除级联、
  导入 API(创建/查询/列表/取消/重试)、admin 作业区完成。导入端点默认关;
  `qwen3.8-flash` 为 lab 验证模型,`qwen3.8-max` 需套餐不用;vision prompt 纳入
  fingerprint `13997606`(SQL 基线未重跑,跨指纹不可比)。
- 实体图:default/default 125 文档已回填实体(115 篇有实体、10 篇大文档
  `unavailable`),父块 1,260/1,653、子块 3,331/4,475(74.4%)、实体行 17,189。
  A/B/C 消融 K8s 0.807/0.635、0.762/0.603、0.677/0.492;C 邻居路低于 B,预登记
  门槛未过,实体抽取与邻居路保持默认关(`KM_DOC_ENTITY_ENABLED=false`、
  `KM_DOC_ENTITY_GRAPH_ENABLED=false`)。覆盖观测随 retrieval-probe 的
  `entity_graph.coverage` 返回;实体/边导出见 `apps/api/scripts/export_entity_edges.py`。
- 评估:SQL 单轮 99 + 多轮 16;延迟/成本基线、指纹与单价表见 `evals/README.md`。
- 门禁:契约三份产物由代码生成并入库,`make contracts-check` 校验零漂移;全量门禁
  见验收记录。

## 下一步

1. 生产部署:secret store 注入 `KM_CONTROL_*` 与 `KM_ADMIN_KEYCLOAK_CLIENT_SECRET`,
   目标 realm 复核管理台会话/角色;生产只允许 Keycloak 服务 token。
2. 真实反代剩余:`/admin/*` 308、WebSocket Upgrade 与 `Sec-WebSocket-Protocol` 透传;
   确认 `KM_AUTH_COOKIE_SECURE`、可信代理头、登录限流、TLS/DNS。本机已演练 `/api`
   剥前缀与 CSP。
3. GitHub Actions billing 解除后核对 codeql/ci/security 与分支保护。
4. 多模态:按真实租户/公开扫描语料与人工领域评审复验 D9,配置目标环境
   provider/页预算/保留期;不启用 `qwen3.8-max`。页预算严格预占,预算锁只覆盖
   “检查+预占”瞬态,不覆盖解析、vision、embedding。
5. 实体图不启用:先修复查询实体路在 K8s 单跳/同文档的回归,再重评邻居候选融合;
   不把空/噪声图路当增益。
6. 语音再出现「没受理」:先查文字事件日志是否有听写事件与 `ask_kongming` 调用;
   无听写事件需另立变更接入转写,有听写未调用工具则收紧模型行为或补确定性路由。
   环境噪声误打断时断句阈值回退 0.5(`END_OF_TURN_THRESHOLD`,不涉协议)。
7. 跨文档多跳/候选池扩容先立 OpenSpec,以 k8s_eval 63 题验收,不按文档特判;
   文档层扩题优先真实租户语料与中文扫描质量样本。
8. 目标 API 镜像与本机镜像同源;扫描件导入页数/字节/日页/并发/保留期按
   `KM_DOC_IMPORT_*` 调整;poppler/pdftoppm 仅保留页图渲染。

## 开放决策项

- X-01 已冻结:快照/命令/用量/注册/只读投影 wire 以锦官为准,本仓不单边改。
  `features` 仅展示;缺失配额维度按未配置(0=不限)。
- 安全类快照按 ADR-0005 使用 last-known,不做时间硬过期;硬过期需单独 ADR 并评估
  停锦官即停服务的可用性。
- 管理台角色撤销窗口由 30m 绝对会话封顶;即时吊销需 Keycloak 会话绑定/introspection。
- 管理台未配置锦官外链地址:计费/共享控制入口直接移除,是否需要外链待部署口径。
- refresh cookie 作用域为 API 同源全路径;同源再挂其他应用前需复评。
- 图片价目已入快照契约,锦官未下发前 managed 只能静态 YAML;只读列表是否隐藏静态行
  待收敛。
- 同一快照内“租户改名并复用旧名且旧租户有引用”按 `tenant_identity_conflict` 拒绝,
  分批下发。
- 直连 LLM 事件边界:失败/0-token 不上报(事件无 status);实体抽取无租户维度,
  事件不带 `tenantKey`;精排无 token 计量不进入。若需调用级观测,另立 `llm.calls`
  指标并与锦官协调。
- 扫描件只走异步导入(pdftoppm+vision),旧入口无文本层 PDF 显式 400 指向导入;
  通用图片 OCR 走 vision。实体图不引入 Neo4j(ADR-015),完整 GraphRAG 触发条件见
  ADR-015/016。
- 导入日页预算采用严格预占,不做“允许负值”的本地余额语义;若后续增加货币钱包,
  再按可接受少量负值的口径单独设计。

## 验收记录

- 2026-11-30 多模态 2.x-8.x:作业状态机、`FOR UPDATE SKIP LOCKED`、启动 RUNNING/
  空源 QUEUED 收敛、源文件保留清理、docs/chunks/pages 原子替换、取消不覆盖旧文档、
  并发预算预占、DOCX/文本页解析均通过测试。页级路由、agent `vision-page` 严格 schema、
  页/块引用、content_hash 幂等、删除级联、导入 API/worker、admin 作业区完成。
  lab:数字检索零回归、扫描文字来源 1/1、表格 6/6、5 格式 5/5;qwen3.8-flash 单页
  0.0011-0.0035 CNY;Tesseract 删除,旧扫描入口 400 指向异步导入。
- 2026-11-30 文档实体图:回填 default/default 125 文档(115 有实体、10 篇
  `unavailable`),覆盖 74.4% 子块/17,189 行;A/B/C 同栈同语料消融 K8s
  0.807/0.635、0.762/0.603、0.677/0.492,默认 0.964/0.929、0.964/0.929、
  0.857/0.786,规模 1.000、1.000、0.993/0.986;C 邻居路逐路 Recall
  0.198/0/0 且低于 B,预登记门槛未过,保持默认关。实体/边 JSONL 导出含租户/
  数据源/文档/父块/子块/实体 provenance。
- 2026-11-30 全量门禁:API 2019 passed/10 skipped/覆盖率 78.09%;Agent 768;
  Admin 9 单测 + 4 e2e;Web 256 tests + 3 e2e;spec 63/63;dead-code、dup-check、
  lint-config 全绿。
- 2026-11-30 聊天断线重看 web 走查:流式中刷新与断网 2.5s 后重看端点接管并续播至
  终态;取消后刷新不续播;375/768/1280 × 亮暗六态无页面级横向溢出。
- 2026-11-30 控制面/身份:真实 Keycloak `kongming-control`(`control:usage`)对隔离
  jinguan(19090)冒烟通过,事件重投仍 1 行;管理台真实 Keycloak 登录、375/768/1280
  无横溢、亮暗/持久化/首帧防闪烁、nginx CSP sha256 放行与负向拦截通过。
- 2026-11-30 会话摘要/语音:三轮摘要落库并注入第 4 轮;multiturn 开/关 16/16;
  full 宽松 99/99、严格 77/99、动态 4/4;语音五项真机复测无新问题。

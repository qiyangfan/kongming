# HANDOFF — 孔明(kongming)

> 四块:当前状态 / 下一步 / 开放决策项 / 验收记录;变更细节归 git log 与 OpenSpec 归档。

## 当前状态(2026-11-30)

- 运行时控制面 10 个 change 与语音、评测延迟成本、直连 LLM 用量归因、聊天断线重看、
  会话前情摘要等 change 均已归档;OpenSpec 2 个 active 提案为实体图与多模态文档摄入。
- 控制面 managed 消费已落地:快照 RSA/JWKS kid、注册/心跳/健康、claim/ack 命令、
  产品事件、直连 LLM 非计费事件、只读投影;Keycloak 服务身份请求 `control:*` 四 scope;
  身份缓存按版本单调应用,`tenant_key` 为作用域锚点;安全类快照缺失/验签失败/版本回退时
  受保护请求 503,控制面缺席按 last-known。
- 管理台独立 `apps/admin`(5174、`kongming-admin-web`、`/admin-auth/*`):侧栏/窄屏
  顶栏亮暗、首帧防闪烁;`infra/admin/nginx.conf` 以首帧脚本 sha256 白名单收口 CSP。
- 用量口径:`sys_llm_usage` 迁移 0078 增 `via`;`record_id` 作行 ID 幂等落库;
  `control.llm_usage_report` 默认关闭,仅 `via=direct`、`status=SUCCESS` 且 token 计量
  生成非计费 LLM 事件。agent 上报、bot 同步、API 实体抽取共用同一入队口径
  (`llmusage/events.py`);精排无 token 计量不进入事件;失败/0-token 只留本地
  `calls_error`。实体抽取补响应 `usage` 采集,`KM_DOC_ENTITY_LLM_VIA` 归因。
- 聊天:`chat_turns`(迁移 0077)在途轮 + Redis Stream 重看缓存
  (`KM_CHAT_REPLAY_TTL_SEC` 缺省 1800s)+ `GET /chat/sessions/{sid}/stream`
  (after/Last-Event-ID 回放续读)+ 启动 `FOR UPDATE SKIP LOCKED` 崩溃收尾;前端刷新
  先重看,404/失败回落 078 有界回查。`chat_session` 摘要(迁移 0079)按条数/估算 token
  阈值滚动生成(失败保旧值、版本 CAS 收口),`history_summary` 注入主图/react 并纳入
  预算段;显式 history 与 persist=false 不注入。`chat_turns` 无独立清理任务(行量级=消息)。
- 语音:工具参数缺失/畸形回退听写原话;单值/单行结果不追加表格提示;断句阈值 0.4、
  静默下限 2000ms;建立中挂断释放拨号锁。真机五项复测(播报后追问、挂断重拨、短句打断、
  单值播报、结果表滚动)未报新问题。
- 检索/文档:默认 28 + K8s 63 + 负例 12 共 103 个不同题面来源 103/103;K8s 检索
  0.810/0.651(跨文档 25 题 0.640/0.360),top-8/10 诊断 0.746/0.778,生产守 top-5;
  五格式回归 5/5;扫描件 OCR 仅作格式回退。Wiki 对照已下掉。
- 评估:SQL 单轮 99 + 多轮 16;延迟/成本基线、指纹与单价表见 `evals/README.md`。
- 门禁:契约三份产物由代码生成并入库;`contracts-check` 在提交后校验零漂移。

## 下一步

1. 生产部署:secret store 注入 `KM_CONTROL_*` 与 `KM_ADMIN_KEYCLOAK_CLIENT_SECRET`,
   目标 realm 复核管理台会话/角色;生产只允许 Keycloak 服务 token。
2. 真实反代剩余:`/admin/*` 308、WebSocket Upgrade 与 `Sec-WebSocket-Protocol` 透传;
   确认 `KM_AUTH_COOKIE_SECURE`、可信代理头、登录限流、TLS/DNS。本机已演练 `/api`
   剥前缀与 CSP。
3. GitHub Actions billing 解除后核对 codeql/ci/security 与分支保护;2 个 active 提案
   按各自 `tasks.md` 推进(实体图先过覆盖/评测闸门;多模态按 ADR-016)。
4. 语音再出现「没受理」:先查文字事件日志是否有听写事件与 `ask_kongming` 调用;
   无听写事件需另立变更接入转写,有听写未调用工具则收紧模型行为或补确定性路由。
   环境噪声误打断时断句阈值回退 0.5(`END_OF_TURN_THRESHOLD`,不涉协议)。
5. 跨文档多跳/候选池扩容先立 OpenSpec,以 k8s_eval 63 题验收,不按文档特判;
   文档层扩题优先真实租户语料与中文扫描质量样本。
6. 目标 API 镜像与本机镜像同源;OCR 预算/语言按 `KM_DOC_OCR_*` 调整,Tesseract 仅过渡,
   vision 达标后由 `add-multimodal-document-ingestion` 收口删除。

## 开放决策项

- X-01 已冻结:快照/命令/用量/注册/只读投影 wire 以锦官为准,本仓不单边改。
  `features` 仅展示;缺失配额维度按未配置(0=不限)。
- 安全类快照按 ADR-0005 使用 last-known,不做时间硬过期;硬过期需单独 ADR 并评估
  停锦官即停服务的可用性。
- 管理台角色撤销窗口由 30m 绝对会话封顶;即时吊销需 Keycloak 会话绑定/introspection。
- 管理台未配置锦官外链地址:计费/共享控制入口直接移除,是否需要外链待部署口径。
- refresh cookie 作用域为 API 同源全路径;同源再挂其他应用前需复评。
- 图片价目已入快照契约,锦官未下发前 managed 只能静态 YAML;只读列表是否隐藏静态行待收敛。
- 同一快照内“租户改名并复用旧名且旧租户有引用”按 `tenant_identity_conflict` 拒绝,分批下发。
- 直连 LLM 事件边界:失败/0-token 不上报(事件无 status);实体抽取无租户维度,
  事件不带 `tenantKey`;精排无 token 计量不进入。若需调用级观测,另立 `llm.calls`
  指标并与锦官协调。
- OCR 只作扫描件 PDF 格式回退;通用图片 OCR 走 vision。图谱先做实体索引/一跳邻居,
  不引入 Neo4j(ADR-015);完整 GraphRAG 触发条件见 ADR-015/016。

## 验收记录

- 2026-11-30 直连 LLM 用量归因与观测口径:三仓归档;真实 Keycloak
  `kongming-control`(`control:usage`)对隔离 jinguan(19090)冒烟:source=kongming、
  kind=LLM、qty=42、model=qwen-plus 落 `usage_events`,重投仍 1 行,
  `usage_records`/`ledger_entries`=0。评审补漏:bot 同步路径接入同一入队口径;
  二次收口:仅成功且 token 计量上报,实体抽取补 usage/`via`,精排明确排除。
- 2026-11-30 全量门禁:API 1991 passed/10 skipped/覆盖率 78.13%;Agent 750/87.55%;
  liannu、Web 256 tests + 3 e2e 全绿;其余静态/依赖/秘密/配置/契约门禁见提交批次。
- 2026-11-30 聊天断线重看 web 走查(评测栈载入工作区代码):流式中刷新与断网 2.5s
  后重看端点接管并续播至终态;取消后刷新不续播;375/768/1280 × 亮暗六态无页面级
  横向溢出,流式中 375 暗色停止按钮可用。
- 2026-11-30 会话前情摘要:三轮问答后摘要落库(104 字,revision 1)并注入第 4 轮;
  multiturn 开/关均 16/16;full 宽松 99/99、严格 77/99、动态 4/4;指纹 b6301898
  (旧 f5d7f009),墙钟 P50/P95 9536/13613ms,成本 0.5093 CNY/99 题。
- 2026-11-30 语音真机复测(用户确认):播报后追问、挂断重拨、短句打断、单值播报、
  结果表滚动五项完成,未报新问题。
- 2026-11-29 评测延迟成本:统计块 P50/P95(墙钟+LLM 双口径)、token、估算成本与
  不可得计数;JSON 基线升级;smoke 6/6;空单价表路径成本不可得。
- 2026-11-29 SQL/文档:单轮 99+多轮 16 全量 99/99(严格 77/99、动态 4/4);
  103 题来源 103/103,新增 16 题 gold 评审 10 PASS/6 PARTIAL;五格式回归 5/5。
- 2026-11-28 问答/文档基线:官方 57 题两次宽松 57/57(严格 41/57、40/57),动态 4/4,
  多轮 11/12 与 12/12;默认检索 0.964/0.929,负例 12/12 不引用。
- 2026-11-27 跨仓联调:快照 v3/v5、注册/心跳/健康、命令 claim/ack、产品事件、只读投影;
  JWKS kid 轮换、停 Keycloak 40s 的 last-known 与恢复后注册/心跳回正。
- 2026-11-27 管理台与反代:真实 Keycloak 登录整页渲染;375/768/1280 无页面级横溢;
  亮暗/持久化/首帧防闪烁;nginx 生产 dist + CSP sha256 放行与负向拦截均通过。

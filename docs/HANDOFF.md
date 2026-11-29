# HANDOFF — 孔明(kongming)

> 四块:当前状态 / 下一步 / 开放决策项 / 验收记录;变更细节归 git log 与 OpenSpec 归档。

## 当前状态(2026-11-29)

- 运行时控制面 10 个 change 与语音轮次收口 change 已归档,主规格 strict 校验通过。
  X-01 managed 消费已落地:快照 RSA `X-Jinguan-Signature` + `X-Jinguan-Key-Id` 按 kid
  拉取并缓存锦官 JWKS(静态 PEM 仅离线 pin)、注册/心跳/健康、claim/ack 命令、
  `/ingest/events` 产品事件、`/service/v1/read-projection` 只读投影;Keycloak
  client credentials 请求 `control:*` 四 scope。
- 身份缓存按快照版本单调应用;租户作用域锚定 `tenant_key`;成员 `subject` 为
  Keycloak UUID,成员停用只撤租户关系;目录 `enabled` 即 `LISTED`;安全类快照缺失/
  验签失败/版本回退时受保护请求 503,控制面缺席按 last-known 继续。
- 管理台独立为 `apps/admin`(5174、`kongming-admin-web`、`/admin-auth/*`、独立
  refresh surface);已提供侧栏/窄屏顶栏亮暗切换、首帧防闪烁(`km-theme`),
  `infra/admin/nginx.conf` 用内联脚本 sha256 白名单而不是放宽 `script-src`。
- Alembic 0074/0075/0076:快照签名列前向修正 TEXT、租户名 128;控制数据按天清理
  (已投递用量 90d/终态回执 180d/失联注册 7d)。
- 语音通话收口:模型问答工具参数缺失/畸形时回退同一句听写原话;无听写仍拒绝,
  不伪造问题;每次语音输入都要求走 `ask_kongming`,未放行的模型自答继续取消。
  单值/单行结果不再追加「详细数据已显示在屏幕上」,只有多行结果表或图表提示
  页面有数据。语义断句阈值 0.4、静默下限 2000ms;建立中挂断立即释放拨号锁,
  旧建立请求迟到完成不会挡住下一次拨号。
- 结果表容器显式 `overscroll-y-auto`,覆盖全局 `overscroll-behavior: contain`;
  表格自身横向滚动保留,鼠标在表格上时页面可继续纵向滚动。
- SQL 准确度:单轮 99 题(32 sakila + 19 olist + 22 扩展 + 20 结构 + 2 负例
  与 4 个动态)加 16 个多轮 case。资产修正后全量 99/99 宽松、严格 77/99、动态 4/4,
  指纹 f5d7f009;表命中 96/99 是 `expected_tables` 补齐前口径,修正后未重跑全量。
  `sakila_struct_010` 定向 3/3;`olist_ext_011` 单题 1/3(复杂多表过滤采样)但
  全量通过。已经落地的通用修复包括:规则 3 ID 投影、DISTINCT 排序、JOIN 同业务键、
  多排序键、排名子查询、规则 13/14 分组前 N 与方言、CTE 校验。
- 文档问答:默认 28 + K8s 63 + 负例 12,共 103 个不同题面统一回归来源 103/103;
  K8s 检索 0.810/0.651(旧 47 子集 0.809/0.660;新增 16 题 0.812/0.625;
  同文档 20 题 0.850/0.700,跨文档 25 题 0.640/0.360);top8/top10 诊断
  0.746/0.778,生产仍守 top-5。修复 data 意图且无表结构时丢弃已召回文档
  (`retr_ext_003`),以及文档名/章节标题代替引用键时的唯一标题别名归一
  (`retr_ext_004/005`);同名标题不猜来源。裸 4 位哈希后缀可归一为合法引用键。
- 文档格式:Markdown 表格、DOCX 表格、PDF 文本层、扫描件 OCR、122 父块长文档
  已固化为 `evals/retrieval/test_format_qa.py`(真实上传→检索→问答→清理),本机
  5/5 通过。DOCX 表格单元格纳入解析;中文 PDF 文本层走 pypdf;无文本层或短于
  `KM_DOC_OCR_MIN_CHARS`(默认 20)的扫描 PDF 走
  `pdftoppm`+`tesseract(chi_sim+eng)` 回退,默认 20 页/60s 总预算/200 DPI,
  工具缺失、超页、超时、空结果显式 400。
- API 镜像已实测含 `poppler-utils`、`tesseract-ocr`、`tesseract-ocr-chi-sim`。
- Wiki 对照(26 题)已下掉:结论 keep 未达 +5pp,主题页维护成本高且产品无入口;
  `retrieval-eval` 中的四条 Wiki 要求已由归档变更 `remove-wiki-eval` 移除。
- OpenSpec 仍有 6 个 active 提案,均 0 任务、未实施:`add-chat-turn-resume`/
  `add-eval-latency-cost`/`add-session-context-summary`/`llm-usage-provenance`/
  `add-doc-entity-graph-index`(实体图,提升跨文档召回)/
  `add-multimodal-document-ingestion`(多模态异步文档理解,ADR-016 提议)。
  ADR-015 记录暂不引入 Neo4j/完整 GraphRAG 的决策。

## 下一步

1. 部署侧注入 `KM_CONTROL_*` 与 `KM_ADMIN_KEYCLOAK_CLIENT_SECRET`,在目标 realm 复核
   管理台会话与角色授权;生产只允许 Keycloak 服务 token。
2. 真实反代剩余项:`/admin/*` 308、WebSocket Upgrade 与 `Sec-WebSocket-Protocol` 透传;
   确认 `KM_AUTH_COOKIE_SECURE`、可信代理头、登录限流口径、TLS/DNS。本机已演练
   `/api` 剥前缀与 CSP。
3. GitHub Actions billing 解除后核对 codeql/ci/security 与分支保护;当前 active
   OpenSpec 提案由各自 owner 推进。工作流/Bot 产品事件按 X-01 `metric` 规则继续扩展;
   eval-nightly 维持原触发条件。
4. 真实语音复测必须覆盖:播报结束后紧接着问新问题、连接中挂断后再次拨号、
   短句「等一下」打断、单值数量播报、结果表上滚轮滚动。若仍出现「没受理」,
   先查文字事件日志是否有听写事件与 `ask_kongming` 调用:没有听写事件说明
   当前供应商未下发转写,需另立变更接入转写;有听写但未调用工具则继续收紧
   模型行为说明或补确定性路由。
5. 断句阈值 0.4 尚缺真实环境 A/B:若环境噪声造成误打断,回退 0.5;调整只改
   `END_OF_TURN_THRESHOLD`,不涉及协议或配置项。
6. 跨文档多跳:扩展集已把缺口量化;top-5 契约内先不改候选池。若做多跳策略/
   候选池扩容,先立 OpenSpec,以 k8s_eval 63 题(尤其
   `k8s_x_09`/`k8s_mx_02`/`k8s_c_01`/`k8s_m_03`/`k8s_c_03`)验收;不按文档特判。
7. 文档层 103 个不同题面已覆盖发布口径;继续扩时优先真实租户语料与中文扫描
   质量样本,不重复单跳;结论边界见 `apps/api/evals/README.md`。
8. 部署侧确认目标 API 镜像与本机镜像同源。OCR 页数/总预算/语言/最小文本层长度
   按 `KM_DOC_OCR_*` 调整;扫描质量差/识别乱码时先重扫或走文本层,不把 OCR
   结果当原文精确引用。Tesseract 仅过渡回退,vision 路径通过质量门槛后由
   `add-multimodal-document-ingestion` 收口删除。

## 开放决策项

- X-01 已冻结:快照/命令/用量/注册/只读投影 wire 以锦官为准,本仓不单边改。
  `tenant_key` 是跨平面作用域锚点;`features` 仅展示;缺失配额维度按未配置(0=不限)。
- 安全类快照按 ADR-0005 使用 last-known,不做时间硬过期;若要求硬过期需单独 ADR
  并明确停锦官即停服务的可用性影响。
- 管理台角色撤销窗口由 30m 绝对会话封顶;即时吊销需 Keycloak 会话绑定/introspection。
- 管理台未配置锦官外链地址:计费/共享控制入口直接移除,是否需要外链待部署口径。
- refresh cookie 作用域为 API 同源全路径;同源再挂其他应用前需复评。
- 图片价目已入快照契约,锦官未下发前 managed 只能静态 YAML;只读列表是否隐藏静态行待收敛。
- 同一快照内“租户改名并复用旧名且旧租户有引用”按 `tenant_identity_conflict` 拒绝,分批下发。
- OCR 只作为扫描件 PDF 的格式回退,不建设通用 OCR 服务;通用图片 OCR 走 vision 路。
  Tesseract 删除、页级路由和异步导入的取舍见 ADR-016 与 active 提案。
- 图谱能力先做实体索引/一跳邻居扩展,不引入 Neo4j;完整 GraphRAG 的触发与升级
  条件见 ADR-015 与 `add-doc-entity-graph-index`。

## 验收记录

- 2026-11-29 当前代码全量测试:API 1920 passed/10 skipped,Agent 737 passed;
  OpenSpec strict 69/69;改动文件 ruff/pyright/mypy/pylint 通过;YAML、链接与文档
  Markdown 检查通过。全量 `make check` 未在当前代码状态重跑。
- 2026-11-29 最近一次全量门禁:`make check` exit 0;当时 API 1918 passed/10 skipped/
  覆盖率 78.04%,Agent 734 passed/87.41%,liannu 23 passed/90.08%,Web 256 tests
  与 3 e2e,contracts/spec 68/68。此后新增测试与删除 Wiki 测试使计数变化。
- 2026-11-29 SQL:官方单轮 99 题 + 16 多轮 case;全量 99/99(严格 77/99、表命中
  96/99 为 `expected_tables` 补齐前口径、动态 4/4,844.25s,f5d7f009)。
- 2026-11-29 文档层:默认 28 + K8s 63 + 负例 12 共 103 个不同题面来源 103/103;
  新增 16 题 gold 片段评审 10 PASS/6 PARTIAL/0 FAIL;多轮 f5d7f009 16/16
  (246.19s;b4e8724e 旧 12/12 保留)。
- 2026-11-29 格式与 OCR:五格式回归 5/5(19.86s);`tests/test_docparse.py`、
  `tests/test_docparse_ocr.py` 覆盖 DOCX 表格、OCR 页序/预算/工具缺失/空结果;
  扫描件夹具实测 OCR 输出 `DEVICE CODE: PDF-2026 / DEPOSIT: 800 CNY`。
- 2026-11-28 问答准确度:隔离栈 cold 全量官方 57 题两次宽松 57/57(严格
  41/57、40/57;表命中 55/57、56/57)、动态 4/4;多轮 11/12 与 12/12;
  扩展 22 题×2 全过;五项通用修复与指纹 8600a6cf 见 evals README。
- 2026-11-28 文档层:默认检索 0.964/0.929、K8s 30 题旧口径 0.833/0.733、
  scale 1.000/1.000;K8s 30×2 来源命中 58/60(2 次 API 超时后 3/3)、引用原文
  评审 52 PASS/6 PARTIAL;负例 12/12 不引用。
- 2026-11-27 跨仓联调:锦官快照 v3/v5、注册/心跳/健康、命令 claim/ack、产品事件、
  只读投影全部通过;JWKS kid 轮换、Keycloak 暂停 40s 的 last-known 继续和恢复
  后注册/心跳回正均通过。
- 2026-11-27 管理台与反代:真实 Keycloak 登录,`/users` 与 `/control` 整页渲染;
  375/768/1280 页面级无横向溢出(768 表格容器内横滚 39px);亮暗切换、持久化、
  首帧防闪烁通过;nginx 挂载生产 `dist` 与 `infra/admin/nginx.conf`,真实登录与
  主题切换无 CSP 违规,去掉 sha256 的负向对照被拦截。
- 2026-11-27 语音自动化:状态机定向 28 passed,网页通话交互 9 passed;真机语音
  复测仍未完成,不记为已验收。结果表悬停滚动浏览器实测通过。

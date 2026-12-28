# HANDOFF — 孔明(kongming)

> 只写下一棒需要的内容:当前口径与现值 / 常见坑与可复现配方 / 下一步 / 开放决策。
> 变更细节归 git log 与 `openspec/changes/archive/`;评测基线与逐题归因归
> `apps/api/evals/README.md`。

## 当前口径与现值

### muniu 可选出口(本机当前)

- 主模型 `deepseek-chat`(2026-12-23 owner 指令自 `qwen-plus` 切换)经 muniu:
  `KM_AGENT_LLM_MODEL=deepseek-chat`,`.env` 侧 `KM_AGENT_LLM_BASE_URL=http://127.0.0.1:8787/v1`、
  `KM_AGENT_LLM_VIA=muniu`;muniu 仓 `muniu.yaml` 已加 deepseek provider
  (adapter=deepseek,base=`https://api.deepseek.com/v1`,上游 key 走进程环境
  `DEEPSEEK_API_KEY`)+ 路由 `deepseek-chat` + CNY 计价(2/8 每百万)。
  muniu 本机启动:`cd muniu && MUNIU_KC_CLIENT_SECRET=<muniu-admin client secret> ./bin/muniu`
  (realm longzhong;secret 可经 fujie Keycloak Admin REST 取);网关数据面 key 沿用
  `KM_AGENT_LLM_API_KEY`,对新路由直接可用(网关 key 按 consumer 不按模型)。
- 注册表同名条目 `qwen-plus` 仍指向 `http://127.0.0.1:8787/v1`;其余注册表条目仍直连。
- embedding 维持独立直连端点;原主 key 被显式固定为 `KM_AGENT_EMBEDDING_API_KEY`,避免主 key 切为网关 key 后破坏 embedding 回退。
- 回滚快照位于本机 `~/.config/kongming/muniu-t5.2-rollback.json`(权限 `0600`)。
- T5.2 评测闭环:单轮宽松 101/102、严格 80/102、表命中 99/102、动态 4/4
  (指纹 `45570e5e` 与 12-08 基线同指纹可比),owner 已裁决放行并维持经 muniu
  网关形态;multiturn 15/16 跨指纹不可比,不判回归。计量对账零差异,`via=direct`
  qwen-plus 增量 0。后续若出现网关级伪迹仍可按留存快照回退。
- `olist_016` 已于 2026-12-28 题面消歧(显式钉死「类目为空的商品也单独计为一组」,
  gold 不变),点测 3/3(loose/strict/recall 全过,deepseek-chat via muniu)。
  题面变更即换指纹;下次全量评测建立 deepseek 时代整体基线(单轮+多轮+表命中一次
  对齐),不单独补 qwen-plus 时代的多轮孤项基线。归档见
  `openspec/changes/archive/2026-12-28-olist016-question-disambiguation`。
- 评测栈配方:API 须加 `KM_CHAT_RATE_PER_MINUTE=0 KM_CHAT_QUOTA_DAILY_CALLS=0
  KM_CHAT_QUOTA_MONTHLY_CALLS=0`(默认 20 次/分钟+日 500 次,批量评测会 429 雪崩);
  跑批带 `-rA` 否则 `-q` 吞统计块;agent 用 `KM_AGENT_INTERNAL_TOKEN`,API/评测用
  `KM_INTERNAL_TOKEN`,两值不同不能混(`.env` 已双写两键,agent 直接读 `.env`)。
- env 栈 Redis 现带运行时 requirepass(compose 未写、重启即失,值由评测容器
  EVAL_REDIS_PASSWORD 持有);`.env` 已补 `KM_REDIS_URL`(db 0,服务/评测共用)。
  测试仍走 tests/conftest 默认 db 15,但其默认密码 `redis123` 是无密码时代写法——
  跑 api 测试须显式 `KM_REDIS_URL=redis://:<真值>@localhost:6379/15`。
- 列级策略评测真链路配方:专用数据源 `column_policy_eval`
  (schema `tenant_column_policy_eval.records`,default 租户);跑法=api(8000)+agent(8001)
  双起后 `KM_EVAL_ACCESS_TOKEN=<超管 access JWT> KM_EVAL_COLUMN_TENANT_ID=<default 租户 id>
  KM_EVAL_COLUMN_TENANT=default apps/api/.venv/bin/pytest apps/api/evals/column_policy -m policy`;
  access JWT 可经与 api 相同 JWT 密钥的 `kongming.auth.tokens.issue(<user_id>,'access')` 铸。
  omit 题断言按规格两分支(星号展开剔除 / 显式引用拒)——NL2SQL 提示词刻意禁
  `SELECT *`,经对话诱导星号展开不可靠,勿回改为单分支断言。
- 管理台本机 SSO 走查配方:起 fujie Keycloak(宿主口 8083,临时 override 避让
  eval-codex 占用的 8080/9000)→ api 内联 `KM_KEYCLOAK_ISSUER=http://127.0.0.1:8083/realms/longzhong
  KM_ADMIN_KEYCLOAK_CLIENT_ID=kongming-admin-web KM_ADMIN_KEYCLOAK_CLIENT_SECRET=<Admin REST 取>` →
  admin vite 绑 127.0.0.1(vite 8 默认只听 ::1,Keycloak 回调走 IPv4 会拒)→ realm
  用户 `demo`(DEMO_PASSWORD 在 fujie/.env);首登后本地 RBAC 需手工绑 SUPER_ADMIN
  (联邦建号只给默认角色)。admin 门禁会话内固定 JWT 密钥对可免每次重登。

### 门禁与工具

- `make check` 全量门禁(api/agent/web pytest+e2e、liannu 1 代 cargo+python、
  静态/类型/导入/依赖/许可/安全/契约/配置 lint)+ `make admin-check`:
  2026-12-28 全仓评审收口后全绿。API 2283 passed / 10 skipped,agent 901 passed,
  liannu 18 passed,web 265 passed,e2e 3 passed;`make admin-check` 22 单测 +
  4 e2e + build 通过。`openspec validate --all --strict` 为 67 passed / 0 failed
  (66 个主规格 + 1 个在册提案 `2026-12-23-clarify-clickable-options`,
  0/10 待实施)。契约由 `make contracts` 生成,路由/模型改动后检查漂移。
- pytest 双保险(api/agent):单用例 `--timeout=120`(挂死即红并打栈)+
  redis 客户端显式套接字超时(`get_redis`:socket_timeout=30 /
  socket_connect_timeout=5 / health_check_interval=30;全仓唯一阻塞命令=
  replay 续读 XREAD BLOCK 15s,勿把 socket_timeout 调到 15s 以下)。
  redis-py 8.x 的维护通知机制在 socket_timeout=None 时会给阻塞读强塞 5-10s
  隐式超时——阻塞命令必须显式配大于 block 值的 socket_timeout,否则续读会
  静默提前中断。
- 覆盖率配置必须保持 `concurrency = ["greenlet", "thread"]`:sqlalchemy async
  经 greenlet 桥执行同步引擎,greenlet 切换不带追踪态,缺此配置时追踪器帧归属
  错位(假覆盖或整块漏记);勿按 missing 行数推断死代码。security-cov 分模块地板
  现值:sqlfw ≥85、guardrail ≥79。
- 结构门禁走 pylint 默认阈值:模块 1000 行、类公有方法 20、局部变量 15、返回 6、
  语句 50。超限要拆模块或抽函数,不要用 disable 绕过;多分支文案映射用规则表驱动
  收敛返回数(先例:`chat/domain_errors.py`)。
- 分层与异常映射现值:领域 `models/service` 规则零框架依赖(import-linter 强制);
  各业务域异常→HTTP 收编到域内 `http_api.py` 的统一处理器,`main.py` 注册
  (connector/store/trigger/auth/guardrail/team/audit/workflow/mcp/chat/rag 等);
  端点内有历史特殊 detail 口径的(如 rag delete_table KNOWLEDGE_NOT_FOUND、
  report 编辑 ValueError→422)保留端点内映射并注释原因。
  组合根机检 `tests/test_architecture_composition_root.py`(AST 扫受管服务裸构造,
  白名单 `_MANAGED_CONSTRUCTIONS`,新增受管服务须登记);后台任务走
  `kongming/background.py` 的 `spawn_background`(强引用防 GC+完成即摘)。
  FastAPI 在异常处理器运行前已走依赖 teardown,拒绝路径审计事件须在 service 层
  commit 后再 raise。
- 当前主要结构:
  - rag 文档域:`documents_service.py` 拆入 service/router/域内模块后删除;
    `documents_repo.py` 为门面,组合 store/query/entities/jobs + common/constants
    (测试 monkeypatch 常量经 `documents_repo_constants` 再导出);检索拆分
    `documents_retrieval.py` / `documents_subquery.py`(依赖单向 subquery ←
    retrieval);`documents_refs.py` 为引用键/实体图参数单源。
  - agent:`graph/nodes/` 一节点一文件;`apiclient.py` 副作用请求走显式语义
    (`_send_post/_send_get` 的 `once`、检查点 PUT 单次);检查点恢复异常不再回退
    整步重放;确认后同批剩余调用由 `pending_tool_calls`/`batch_continuation` 续跑;
    流式 ReAct 只在唯一外层构造终态帧。
  - toolcall:`handlers.py`(分发执行)+ `confirm.py`(确认流);连接器/MCP 外部
    写在调用前提交 `EXECUTING` 状态(迁移 0091,见下),系统公告仍走原幂等流程。
  - chat:拆 `query_prep.py`/`turn_ops.py`,`chat/service.py` 只保留主流程;
    `chat/dependencies.py` 装配 RAG 时须带团队成员读取器(否则历史回写会把团队
    样本写成公共范围)。
  - 共享前端:`@kongming/ui/app-shell` 提供路由 suspense/QueryClient 工厂;
    `packages/api-client/src/response.ts` `throwIfJsonError` 统一处理下载接口 2xx
    返回 JSON 错误体,`download.ts` 统一浏览器下载,页面不直接手写 raw fetch。
- 测试隔离现值:conftest 用例级 TRUNCATE 回归静态清单 `TRUNCATED`
  (动态枚举 pg_tables 会把 fixture 自建证物表一起清掉);清单漂移由
  `tests/test_truncate_manifest.py` 校验,新迁移建表漏登记须补表名。本地 pg 为
  trust 认证时,`test_datasource_execute::test_password_change_evicts_and_rebuilds`
  与 `test_auth_failure*` 的「错误密码认证失败」断言必然失败(环境态,非 bug;
  CI scram-sha-256 下通过)。
- 共享 env 栈的 redis-server 以仓库根为工作目录启动(SAVE 触发时把 `dump.rdb`
  写进仓库根);`.gitignore` 已忽略,见到不入库,也别当项目文件删。
- `compose-check`/`up`/`down` 走 `CONTAINER_CLI`(默认 `docker`,本机宿主为
  OrbStack);有 podman CLI 的环境以 `CONTAINER_CLI=podman` 覆盖。pg/redis 端口只绑
  `127.0.0.1`;redis 强制 requirepass(`KM_REDIS_PASSWORD` 缺失拒启);pg 主机端口
  可配 `KM_PG_HOST_PORT`;`.env.example` 与 compose 的键同步由
  `test_env_example_sync.py` 把关。
- SQL 安全引擎运行时现值:双面消费 PyPI `liannu==3.0.2`(新增
  `guard_with_catalog`/`release_with_catalog`/`advisory`,修复限定列引用选择列表
  脱敏漏改),`sqlguard_mode` 默认 **primary**(安全引擎权威判定,内置 SQLGlot 路径
  为降级回退;引擎缺失/自检失败/请求级异常三级降级均不阻断并留痕;观测期可配
  `KM_SQLGUARD_MODE=shadow`)。闸层判据为「含 verdict 即拒绝、
  `plan_version=="plan/1"` 即通过」,契约测试在
  `apps/api/tests/test_sqlfw_engine.py`;策略清单单源在
  `apps/api/kongming/sqlfw/liannu_policy.py`。列级规则/标签、目录、SQL 解释与
  审核发现、负载分析已承接,行为契约进主规格 column-policy/sql-execution/
  sql-understanding/sql-workload-analysis。默认执行路径按 ACTIVE 列规则调用
  `guard_with_catalog`/`release_with_catalog`,目录缓存 60 秒并在数据源或规则变化时
  失效;负载分析只取 PASS 执行样本、不回显 SQL 原文,先取元数据再读 SQL
  (1000 条 / 16 MiB 上限,标识不一致返回 409 防并发删除)。
- `packages/liannu` 为第 1 代引擎留存(Rust 原生扩展,ADR-017,maturin + PyO3,
  sqlparser-rs):现仅作基线 fixture 宿主与三方对拍资产(`make liannu-check` 先跑
  cargo fmt/clippy/test 再跑 Python 门禁);开发机需 cargo 在 PATH。已知行为差异:
  PARSE_ERROR 明细文本随解析器变化(基线回放按前缀比对);括号外深链兜底为 AST
  深度上限。Rust 依赖审计走 `packages/liannu/deny.toml`。api/agent 的 `_load_engine`
  惰性加载会持久存入 `_engine`,测试断言影子/降级计数一律用增量口径(进程级累计)。
  orjson 3.13.0(langgraph-sdk 传递依赖,agent 代码无直接使用)有 4 条 PYSEC
  通告且上游暂无修复版,supply-chain/Makefile 以 `--ignore-vuln` 显式豁免;修复版
  发布后须移除豁免并复跑审计。GitHub Dependabot 同源 4 条告警已按 tolerable_risk
  dismiss 留档,上游修复版发布升级时先 reopen 再关闭。
- pnpm/node/openspec 都由 mise 提供(仓内 `mise.toml` 钉 pnpm 11.24.0、node 24、
  python 3.13,全局钉 openspec 2)。非交互 shell 若 PATH 缺 mise shims,
  `make contracts-check`/`lint-config`/`dead-code` 会误报 pnpm 缺失、spec-check
  误判 openspec 未安装而跳过;先补 `~/.local/share/mise/shims`。
- 依赖通告口径=能升级就升级,不堆豁免:`pnpm audit` 现为 0 通告;
  `pnpm-workspace.yaml` overrides 只保留漏洞区间键升级与跨 major 修复线
  (sonarjs 的 minimatch ^10→11.x),禁用裸键 override;pnpm 11 只认
  `pnpm-workspace.yaml` overrides,`package.json` 的 `pnpm.overrides` 会被忽略。
  Dependabot npm 生态目录必须指仓库根(pnpm workspace 锁文件在根),指子目录静默
  失败。orjson 3.13.0 四条 PYSEC 为唯一豁免,修复版发布后移除。
- `lint-config` 的 yamllint 扫仓库根全部 YAML:浏览器工具残留目录(如
  `.playwright-mcp/`)按 `.yamllint.yml` ignore 规则加,勿入库。

### 认证、权限与安全边界

- access token 带 `surf` 声明(`admin`/用户)。管理台会话接口依赖 `AdminUser`,
  不认非 `surf=admin` 的令牌;用户端接口仍用 `CurrentUser`。令牌切换后旧的缺少
  `surf` 的 access token 需重新登录获取。
- OIDC state 规则单源在 `kongming/auth/oidc_state.py`:每个待完成登录写独立
  Cookie(`<前缀>_<state sha256>`,值 `时间戳.state`),上限每登录面 8 项、超限清
  最早项;回调只删自己的 Cookie,避免并发回调互相覆盖。旧版聚合
  `<前缀>` Cookie 仍可读取并逐步清理。用户面与管理台各自保留 Cookie 前缀和
  回调响应处理;Redis state store 校验对象与字段类型,非法值返回 401。
- 租户与团队:普通用户租户列表只返回 `ACTIVE` 租户;团队成员改角色/移除先锁
  团队再校验,防并发移除末位 OWNER。
- 数据源测试连接:编辑态密码留空时仅当 host/port/database/username 与库存记录
  完全一致才复用库存密文;改任一连接目标必须重填密码。连接器存量密钥仅允许用于
  已保存的允许主机;连接器/MCP 出站有私网/链接本地地址防护。
- agent 内部令牌比较用常量时间;附件读取 URL 路径逐段编码;模型/回调响应形状
  异常按领域失败降级。
- 控制面:快照发布前先应用身份缓存,应用失败不将未生效快照暴露为安全上下文;
  快照首次加载加锁串行;用量写 outbox 失败把事件放回队列(满则丢最旧)。
- 管理台前端导航与敏感操作按当前用户权限过滤;共享错误页由应用提供返回入口,
  管理台按 `ADMIN_NAV` 权限选第一个可访问入口,无可访问入口回登录页;用户端
  继续按 `visibleNav` 选地址。

### 控制面 / 用量 / 会话 / 语音

- 控制面 managed 消费:快照 RSA/JWKS kid、注册/心跳/健康、claim/ack 命令、产品事件、
  直连 LLM 非计费事件、只读投影;Keycloak 服务身份请求 `control:*`;身份缓存按版本
  单调应用,`tenant_key` 为作用域锚点;安全类快照缺失/验签失败/版本回退时受保护请求
  503,控制面缺席按 last-known。管理台为独立 `apps/admin`(5174、`kongming-admin-web`、
  `/admin-auth/*`),`infra/admin/nginx.conf` 以首帧脚本 sha256 白名单收口 CSP。
- 用量口径:`sys_llm_usage` 迁移 0078 增 `via`;`record_id` 行 ID 幂等;
  `control.llm_usage_report` 默认关闭,仅 `via=direct`、`status=SUCCESS` 且 token 计量
  生成非计费 LLM 事件;agent 上报与 bot 同步共用同一入队口径;失败/0-token 只留本地
  `calls_error`;精排无 token 计量不进入事件。
- 聊天:`chat_turns`(0077)+ Redis Stream 重看 + `GET /chat/sessions/{sid}/stream`
  续读 + 启动崩溃收尾;刷新先重看,404/失败回落有界回查。`chat_session` 摘要(0079)
  按条数与估算 token 滚动生成,失败保旧值、版本 CAS 收口;显式 history 与
  persist=false 不注入。问答响应与流式终态事件纯增 `fallback_type`
  (CHITCHAT/CLARIFY,其余空),历史回显不带;web 未据此分流。
  BLOCKED 用户文案按 `chat/domain_errors.py` 规则表映射(列级三码
  COLUMN_DENIED/LIMIT_NOT_ENFORCED/CATALOG_REQUIRED 已入表),REJECTED 与 FAILED
  均带 `error_detail` 原始技术原因。
- 语音:工具参数缺失/畸形回退听写原话;单值/单行结果不追加表格提示;断句阈值 0.4、
  静默下限 2000ms;建立中挂断释放拨号锁。STT 上传限长改流式分块
  (`_read_audio_limited`):multipart 下 `request.stream()` 报 Stream consumed,
  必须读 UploadFile;上限单源 `stt/service.MAX_AUDIO_BYTES`(15MB)。

### 检索与文档

- 检索面模块地图:`documents_retrieval.py` 只做读取与编排(召回/实体图/精排,
  产物 DocRetrieval);摄取面(上传/画像/实体抽取)在 `documents_ingest.py`;多跳
  子查询分解召回族在 `documents_subquery.py`(线索常量 + 判定 + 子问补检/扩展,
  依赖单向 subquery ← retrieval);仓储门面 `documents_repo.py` 组合
  store/query/entities/jobs 五实现 + common/constants 基座,对外形态不变。
- 生产父块窗口 top-20;复合问句先按问号确定性分句,问号不足两段时按强对比
  线索(while/whereas/compared/然而/相比/分别)分句,引文内不切、每段有最短
  长度;原问保留父块前 3,子问只走向量/全文并按父块 RRF 补足。子问文档内父块
  扩展只在子问整体跨文档或原问为多跳/并列形态时执行;单句多跳问句在已命中
  文档内补一条父块邻域证据。代词子句触发链接一跳与提及第三跳(未覆盖文档
  标题),均最多补目标父块/来源父块各 1。
- 文档结构图:迁移 0082 `rag.document_links`;上传与异步导入自动提取 Markdown 链接;
  回填脚本 `apps/api/scripts/backfill_document_links.py` 按租户幂等覆盖。链接键只去
  文档扩展名,不把版本后缀当扩展名;图片语法不计入链接。
- 实体链接/二次取证(固定启用,无部署开关;回退=代码回退并重跑判据):迁移 0083 文档
  画像;子句级精确别名 + 画像近邻链接,代词继承二级答案目标;最多 2 个链接目标/2 条
  补充查询;内部检索有链接时才返回 `doc_plan`。知识道答案按 `doc_plan` 检查子句覆盖,
  缺失时补检并重答一次,覆盖不升或无新增来源恢复首次答案;融合/图片/附件不触发。
  参数固化在 `documents_linker.py`(画像 top-3/门槛 0.55/短语 0.10/上下文 0.40/
  图回退弱画像 0.65)。存量部署启用前先跑 `backfill_document_links.py` 再跑
  `backfill_document_profiles.py`。
- 降级边界:子问召回、第三跳提及、链接图查询、父块扩展任一失败均按空路/原序返回;
  单句单跳不触发分句与桥接,单句多跳触发文档内邻域扩展;画像向量化/落库/回填失败
  只降级,不阻断文档入库;embedding 返回数量不匹配时按失败处理,不写空向量。
- 实体角色索引与跨文档桥接(收窄形态,边界与重开条件见 ADR-015):迁移 0085 重建
  `rag.document_chunk_entities`(带 `role` 与角色 CHECK)并新增
  `rag.document_entity_jobs`,0086 补 `document_id` 索引;抽取角色化(锚点角色=运营商/
  注册号/型号/产品/合同号/组织),匹配键收敛企业法律后缀;上传/导入同事务登记作业,
  worker 领取、重试至上限 3、启动回收;就绪门禁=有锚点 + 无排队/执行中作业 + 子块
  覆盖 ≥0.3。种子父块:带引文按两路最佳名次,其他按问句定位词重合度再按命中集中度;
  种子实体优先取命中父块的兄弟子块,不足时回落文档级锚点并与短词头变体合并。触发
  条件=首轮命中未覆盖问句实体或问句带中英文并列/比较/枚举线索。邻居只跨文档、一跳、
  角色加权,按父块聚合且每文档最多 2 个父块;标题行「编号 — 主体」作额外锚点,为其他
  含主体文档补标题父块 + 至多 2 条正文证据父块,桥接父块在最终 top-20 保留固定名额。
  未配置抽取端点时行为与引入前一致;存量文档先跑 `scripts/enqueue_entity_jobs.py`。
  不恢复查询实体 join 路与部署开关,参数随代码固化(回退=revert)。
- 桥接锚点 df 口径:种子路与标题主体桥同用「出现的文档数 ≤ 已建索引文档数 25%」,
  且阈值不低于 2(跨文档桥接的最小形态)——语料不足 8 份时比例阈值会把所有锚点
  剔掉,图路径恒空却仍报「已启用」。
- 邻居路:配额 40,等权并入 RRF,多跳问句再给跨文档邻居保留提升名额(每文档至多 2、
  总量不超过 `top_k` 的一半,`top_k ≤ 6` 时同样生效)。A/B 已定案:去掉 RRF 等权、
  只留提升名额在 NTSB 上 0.807/0.526 → 0.649/0.316,**否决**;配额 200 → 40 在
  NTSB/K8s/默认/MultiHop-RAG(1,410 题)逐字相同,采纳 40,出现召回回落时回退单点
  常量。
- 命中合并:原问命中在前、按引用键去重,总量硬上限 20;有补检时为补检预留 5 个名额,
  没用满的名额回填原问溢出部分。
- 提示预算:文档道与融合道都按 `prompt_budget(task)` 收敛——问句/数据结果面/槽位契约
  块不可切,文档块按命中次序从尾部裁剪并随 trace 下发;未裁剪时与无预算路径逐字
  一致;融合道不可切段本身超预算时回退纯数据答(与 doc_answer 的 LlmError 上抛语义
  不同)。净化、槽位契约与 sources 投影只认实际下发的块。
- 引用净化:负向断言分句内剥离合法键标记(分句时把句末标注并入前一分句,不挪动
  标记位置);数字别名兜底要求别名后是分隔符或结尾;全数字尾段且前缀不属于当前命中集里已知
  文档名/别名的业务编号原样保留,前缀是已知文档名的仍按非法键降级。极性问题未覆盖时,
  正文删除引用标记且正文来源为空;仅被整答规则删除的合法引用作为 `related_references`
  返回,界面单列「相关参考」。负向分句先删除的引用、非法引用和模型未引用的文档不进入
  参考;参考不参与覆盖判定。同步问答、流式终态与历史消息一致,旧消息缺字段时按空列表
  处理。
- 入库两条路径口径不同:同步上传 `content_hash=sha256(解析后文本)`、不写页元数据;
  异步导入 `content_hash=sha256(原始字节)`、写页/解析档/版本。导入只对自身写出的
  文档幂等跳过(按 `parser_version` 对齐,不跨入库方式比 hash);同步重传覆盖导入文档
  会清空页级数据。幂等跳过的重复上传/导入会补登记缺失的抽取作业行,但只在「该数据源
  整体还没有实体行」时;部分索引的存量文档走 `enqueue_entity_jobs.py` 回填。
- 作业回收:导入作业超 60 分钟无进展收敛为 FAILED/INTERRUPTED(更新时复核最新进度,
  避免与正在上报的作业竞态),实体作业同阈值回队重领,两者都按进程内活跃集排除;
  实体作业终态写只改 RUNNING;实体抽取的查询/抽取异常都记为 ERROR,含 HTTP 源抽取
  的私网/链接本地/保留网段检查与 DNS 解析校验。上传/导入源文件写盘后若登记失败同步
  删文件,避免孤儿文件。
- 端点边界:文档/块列表 `limit`/`offset` 有界(缺省上限 1000 / 2000,越界 422,超限
  截断并告警);导入作业列表 `limit ≤ 200`、`offset ≥ 0`,越界 422;手动补抽抽取失败
  502 `DOC_ENTITY_FAILED`、本地落库失败 500 `DOC_ENTITY_PERSIST_FAILED`,都保留排队
  作业;上传与导入拒收含「 §」的文档名;画像别名整表读按 `document_id` 倒序取最新
  5000 行,超限截断并告警。文档删除/补全/分块接口必须带 `datasource_key`(默认
  `default`)并校验文档归属;列注释只返回公共与当前调用者所属团队条目;评分证据
  按租户+数据源取 `source_ref`;重用 RAG 回调对非预期 JSON 形状必须降级而非打断整批。
- RAG 团队与历史样本:调用者团队按当前租户查询(不跨租户拼接团队 ID);历史样本
  `visible_teams` 空集合表示公共,非空表示仅对应团队可见。迁移 0092 新增
  `rag.query_history.visibility_verified`:`upgrade` 先加列默认 FALSE 再改默认 TRUE,
  存量行保持 FALSE 并退出召回与覆盖;修复后的回写/提升把该列写 TRUE。旧版本误写为
  公共范围的存量样本不会自动改回团队范围,需重新回写或人工评估;降级删除该列后旧
  未核验样本会重新进入召回。
- 试跑观测:门禁未就绪原因分 `jobs_pending`(作业未清空,索引在变)与 `no_anchor`
  (无锚点角色实体,稳定态);试跑端点在门禁不通过时也补齐覆盖计数,主检索路径不查。
- 扫描件走异步导入(`pdf → pdftoppm → agent vision`),默认启用;vision 未配置时扫描页
  显式失败、文本页仍可用;Tesseract 已从主流程/配置/镜像删除。公开扫描语料
  public_scan 12 份完成来源/问答/表格 AI 复核,未经人工领域评审。
- 表说明召回前读结构图:图完整时向量/全文各多取一倍候选,剔除图管辖 schema 里已不是
  真实表的索引行再融合;不自动删行。
- 文档答案引用纪律:文档答案提示要求多子问/多文档逐项标注支撑来源;不替模型选择来源、
  不注入引用键、不自动补 sources。文档答温度 0;极性未覆盖时正文零来源、相关文档
  单列参考;规则类并列问句由意图路由提示判为 knowledge 且不澄清;融合态无表结构
  且有文档时走文档答。裁定不追单轮满分、不因单题回写定向规则;稳定未过项属
  答案级 gold 严格口径(第二篇 gold 引用未标,答案本身未缺失),见「评测现值」。

### SQL 问答口径(`sqlsemantic`/`sqlattribution`/`sqlamount`/`sqltimebasis`)

- 归属判定起点是被计数或聚合的事件/金额表;默认归属路径只在最短路径中选;归属不唯一
  时回答附口径说明(`insights` 的 quality 条目,不经模型);问句点名全部所用归属路径
  时放行,只点名其中一条不放行其余绕行;自愈耗尽仍绕行才反问候选路径。绕行表只作
  连接用途时原地换成默认路径,改写结果须过全部预检。
- 交易金额问句的聚合必须取金额角色表;查询里只有金额表而问句点名相连事件表的笔数/
  时间同样拦;定价口径不拦。自愈指令点名清单外表时,下一轮提示补该表结构。
- 确定性改写替换 SQL 时同步写回空的 `attribution_notes`;复合外键的修正方向写明每一列
  连接条件。

### 前端与共享标准

- 用户看到的时间统一走 `@kongming/api-client/datetime`:
  `formatDateTime`(本地时区 `YYYY-MM-DD HH:mm`,可补秒)、`formatDate`、
  `formatSessionDateTime`(当天 `HH:mm`、其他日期 `M/D`)等;页面与新增源码禁止
  直接调用 `.toLocaleString/.toLocaleDateString/.toLocaleTimeString`。日期范围
  请求用 `@kongming/api-client/date-utils` 的 `startInclusive`/`endExclusive`
  (本地零点转 UTC,勿手写 `${date}T00:00:00Z`)。web/admin 宪法测试会扫描本地
  日期格式调用。
- 共享错误页由调用方提供返回地址/按钮文案:用户端按 `visibleNav(user)`,管理台按
  `visibleAdminNav(user)` 选第一个可访问管理入口,无入口回 `/login`;不要让共享
  错误页内置用户端导航。
- 下载接口用 `api.postBlob`/`getBlob` + `response.ts` 的 `throwIfJsonError`(2xx
  但返回 JSON 错误体时抛 `detail`),文件落盘用 `download.ts` 的 `downloadBlob`;
  公开页面用 `publicPost`,不直接手写 `fetch` 解析错误体。
- 认证状态清空会通知订阅者清空 QueryClient 缓存;销毁/切换账号后不得保留上一身份
  查询数据;破坏性操作统一用 `packages/ui` 的 `ConfirmDialog`(窄屏贴底抽屉、
  `sm+` 居中,支持错误文案与待定文案),禁止 `window.confirm`。
- 共享标准件与双仓脚本:`../FRONTEND-CONSTITUTION.md` 与
  `../scripts/sync-frontend-standard.sh` 的标准源统一为 Kongming 的
  `packages/ui/src`,列表标准件名为 `DataView`(已收编组件见同步脚本 SHARED);
  改共享组件先改本仓再同步。

### 评测现值

- 检索主线题集:NTSB 19 题 @20(图开 0.974/0.947、图关 0.132/0.053,专用数据源
  `ntsb`;17 道跨文档题图开 1.000/1.000,同文档多跳 1 题仍为边界)、K8s 63 题 @12
  1.000/1.000、默认 28 题 @12 1.000/1.000、规模 74 题 @12 1.000/1.000。外部基准:
  SEC 8-K 133 题 @20 0.671/0.549、MultiHop-RAG 300 题 @20 0.521/0.250、巨潮公告
  140 题 @20 0.812/0.693、内部产品手册 45 题 @20 0.879/0.822。NTSB 答案级在引用
  纪律收口后复跑 19/19 题通过、gold 64/64 进入 sources(1.000);单轮 LLM
  采样有波动(此前旧代码曾 18/19、gold 63/64),不承诺逐次复现。逐路 Recall、
  外部基准与逐题归因见 `apps/api/evals/README.md`。
- 口径提醒:图路径收益取决于「具体锚点是否跨文档重复」——事故报告是决定性的,企业
  公告类是**小效应且部分不可区分于噪声**(配对 bootstrap 复核过),产品手册≈0;不要
  预期它在企业文档域带来可观提升。NTSB 题面是中文、语料是英文,增量几乎全由邻居路
  承担,与同语言语料的 +1.5pp 不是同一条件下的对照。
- SQL 评估:2026-12-08 单轮 102 题宽松 102/102、严格 82/102、表命中 98/102;
  旧提示词版本下多轮为 16/16,本次未复跑。两次提示词指纹不同,不能直接判定回归。
  表未命中的 4 题当前数据上的结果均符合严格匹配;其中 `sakila_struct_005/008`
  已核实题意是员工本人住址所在城市:题面、参考 SQL 和 `expected_tables` 统一为
  `staff.address_id → city`;同城数据结果不变,员工与门店不同城时参考 SQL 与模型
  生成 SQL 同取员工地址城市。2026-12-08 的表命中 98/102 是修正前成绩。
  `sakila_struct_013/014` 继续覆盖门店所在城市口径。逐题见 `apps/api/evals/README.md`。
- 2026-12-17 单轮 102 题真链路(deepseek-chat via muniu):宽松 101/102、严格 80/102、
  表命中 99/102;严格未过 21 题均属既知形态差异(数值无错);与 12-08 同指纹基线
  Δ(宽松 −1/严格 −2/表命中 +1)落在采样方差带内,owner 已裁决放行。
  跑批服务的提示词指纹与当前一致,但接口尚未包含相关参考字段;本次 SQL 评测不能
  证明相关参考的真实联动。相关参考已通过自动测试及模拟数据的浏览器检查。
  `accept_clarify` 以响应 `fallback_type=CLARIFY` 识别。
  文档问答 103 题来源命中 102/103(唯一 `neg_10` 为引用抽样波动,回答内容正确;
  负向断言分句内的引用标记已确定性剥离,sources 随正文重算);文档答案级多轮复跑
  100/103、99/103,稳定未过为第二篇 gold 引用未标(答案本身未缺失,属答案级 gold
  严格口径);NTSB 答案级同轮 19/19、gold 64/64(1.000)。
- 列级策略评测(2026-12-23 真链路):经 muniu deepseek-chat 跑通,独立数据源
  `column_policy_eval`;脱敏断言 / 拒绝 BLOCKED+码 / omit 规格两分支断言。运行
  配方见上方「列级策略评测真链路配方」。

### dev 库现状(本地评测残留,不要当成生产数据)

- 数据源与语料:`multihop` 609 篇、`sec8k` 364 篇、`cninfo` 200 篇、`ntsb` 38 篇、
  `foxess_cn` 47 篇(内部文档)、`foxess` 8 篇、`sakila` 10 篇;`default` 125 篇(含
  K8s 与默认评测语料);`column_policy_eval` 为列级评测夹具数据源
  (schema `tenant_column_policy_eval.records`,default 租户)。
- 清理口径:`DELETE FROM rag.documents WHERE datasource_key='<key>'`(级联清块/页/
  实体/作业/画像/链接)再删 `public.sys_datasource` 同名行;内部语料(`foxess_cn`)
  评测完必须清。外部语料与题集不入库,只入库转换脚本。
- 迁移:本地 dev 库当前停在 **0089**,仓库迁移头为 **0092**
  (`0090_user_prefs_column_types`、`0091_tool_exec_state`、
  `0092_query_hist_visibility`)。启动本地服务前先 `cd apps/api && uv run alembic upgrade head`。
  **坑**:0085 的表结构此前被手工应用过,alembic 版本停在 0084,直接 `upgrade head`
  会撞表;已补 `ck_doc_entities_role`、把索引名对齐迁移命名并 stamp 到 0085 后再升级。
  别的环境若同样手工应用过,照此处理(先核对列/约束/索引,再 stamp)。
- 0091 回退:降级把 `sys_tool_audit.status='EXECUTING'` 的记录改成 `ERROR` 后恢复
  原 CHECK,可能丢失「执行已开始未确认」标记,回退前先确认没有进行中的外部确认。
- 0092 回退/数据影响:升级后 `rag.query_history` 存量行
  `visibility_verified=FALSE` 并退出召回/覆盖,新的成功回写与样本提升写 TRUE;
  降级删除该列后旧的未核验样本会重新参与召回。本地评测若发现历史样本变少,先确认
  是否尚未由新代码重新回写验证,不要把旧行直接手工改 TRUE 绕过团队范围检查。

## 常见坑与可复现配方

- 契约门禁与容器 CLI:`contracts-check` 已改「快照→按源码重生成→与快照比对」口径——
  合法的 OpenAPI+类型配套改动在未暂存时不再被 `git diff` 误报,改路由后仍须
  `make contracts` 并配套提交;容器命令参数化 `CONTAINER_CLI ?= docker`,本机 docker
  CLI 默认 context 已切 **OrbStack**,podman CLI 本机不存在。api/agent Pyright 0 错误。
- 带外 DDL 与迁移重放:`0074_control_snapshot_signature_width` 与
  `0076_control_snapshot_signature_text` 是带外 DDL 的对账产物——0074 把
  `control.snapshot.signature` 改 TEXT,但部分已存在的库曾手工停在 VARCHAR(512),
  0076 用逐字符相同的幂等 ALTER 抹平分叉。教训是 schema 变更必须走迁移,禁止手工
  ALTER 生产库,否则迁移链不再是事实源。
- trigger 表迁移立项纪律:`sys_trigger_definition` 已现同域三期追补形态
  (0019 建表 → 0045 加 retry → 0050 加 EMAIL/7 个 imap 列并 drop-recreate
  `ck_sys_trigger_def_type` → 0062 加 task_template 并 drop-recreate
  `ck_sys_trigger_def_target`)。后续触发器新形态立项时按 spec 一次建全(ADR-004),
  不再分批加列;CHECK 值域扩展沿用 0050 式 drop-recreate 模板。
- 评测栈:`/tmp/km-fix` 下的启动脚本已被系统清掉;现役 18010/18011 进程用手动方式
  重启到当前代码:旧进程 `ps eww <pid>` 导出环境(多行 PEM 会按行截断,JWT 密钥对
  直接 `openssl genpkey` 新生成,令牌自签自验即可)、api 从 `apps/api` 起、agent 从
  仓库根起。两个坑:①api 需要的 `KM_DB_PASSWORD` 等变量不能带进 agent 环境——agent
  启动自检发现数据库凭证会拒起(信任边界,刻意),两边分开起;②`kongming.auth.tokens.issue`
  是**同步**函数,不要套 asyncio。`/auth/login` 已随 Keycloak 形态移除,评测用
  `KM_EVAL_ACCESS_TOKEN`(升级后新签发的 access token 带 `surf`,旧 token 管理台不可用)。
- env-postgres 已迁到 docker:`docker-compose --profile pg up -d postgres` 或
  `docker start env-postgres`;`docker compose` 子命令不可用,只有独立版
  `docker-compose`(v5.6.0)。
- 检索评测:`KM_EVAL_API_BASE` + `KM_EVAL_ACCESS_TOKEN` + `KM_EVAL_RETRIEVAL_DATASET`,
  `NO_PROXY=localhost,127.0.0.1` 必须固定(含 `[::1]` 会让 httpx 代理白名单解析失败)。
  harness 在图路径因 `jobs_pending` 停用时显式失败,不要拿降质数字当基线。
  仓库内可直跑的题集=ntsb_eval/默认/k8s/规模四套,另有内部手册
  `foxess_eval.yaml`+`corpus_foxess/`(8 篇)已入库;SEC 8-K、MultiHop-RAG、巨潮的
  题集 yaml 曾只存 /tmp 已被清(语料仍在 dev 库,datasource
  `sec8k`/`multihop`/`cninfo`/`foxess`),要复跑先用 `evals/retrieval` 的
  prepare/采样脚本从外网重建题集。
- 共享测试库 `kongming_test` 被别的 worktree 升到其迁移头时,本工作区 pytest 在
  setup 报 `No such revision`——改用独立库或重建,不要只改 `alembic_version`
  留孤儿表。并发跑 pytest 会互相污染共享测试库(fixture TRUNCATE 死锁、identity
  行被清导致 401)——门禁串行跑。
- 共享 Postgres:`env-postgres` 已加 `init: true`;仍不要在容器内跑 `psql` 或用会
  提前关闭输出的管道(SIGPIPE 会让 postmaster 重启全部后端)。
- 参数同时出现在 `INSERT ... SELECT` 列表与子查询 `WHERE` 时,PostgreSQL 会报
  `inconsistent types deduced`——写显式 `CAST`。
- 「不阻断主流程」的 try/except 会吞掉 SQL 缺陷:降级/补登记路径必须有对应单测,
  否则静默失效。
- 语料转换脚本写前清空输出目录,并在报告里核对「语料目录文件数」——否则指纹算法
  变更后会重复上传整份语料。
- 大语料抽取成本参考:MultiHop-RAG 609 篇约 7.9 小时 / ¥6.6,跑全量前先定规模;
  SEC 采样脚本按 robots 允许路径抓取,须保留声明 User-Agent 与限速(每次请求间隔
  1.5 秒)。
- 并发与重放红线:OIDC 每个待完成登录独立 Cookie,回调只删自己那枚;Agent 检查点
  写入是单次 PUT,恢复失败不得回退整步重跑;连接器/MCP 外部确认写操作执行前必须
  先提交 `EXECUTING`,恢复见到该状态只能提示核实,不能自动重放。

## 下一步

1. 生产部署:先跑 `0090`–`0092` 迁移,再启动新版本;secret store 注入
   `KM_CONTROL_*` 与 `KM_ADMIN_KEYCLOAK_CLIENT_SECRET`,目标 realm 复核管理台会话/
   角色;生产只允许 Keycloak 服务 token。升级后旧 access token/管理台会话需重新登录。
2. 真实反代剩余:`/admin/*` 308、WebSocket Upgrade 与 `Sec-WebSocket-Protocol`
   透传;确认 `KM_AUTH_COOKIE_SECURE`、可信代理头、登录限流、TLS/DNS。
3. 多模态:公开扫描语料已完成 AI/程序复核;当前无真实租户,人工领域评审仍待。配置
   目标环境 provider/页预算/保留期;不启用 `qwen3.8-max`。页预算严格预占,预算锁只
   覆盖「检查+预占」瞬态,不覆盖解析、vision、embedding。
4. 语音再出现「没受理」:先查文字事件日志是否有听写事件与 `ask_kongming` 调用;无
   听写事件需另立变更接入转写,有听写未调用工具则收紧模型行为或补确定性路由。环境
   噪声误打断时断句阈值回退 0.5(`END_OF_TURN_THRESHOLD`,不涉协议)。
5. 文档层扩题优先真实租户语料与中文扫描质量样本;不按单题调参。
6. 目标 API 镜像与本机镜像同源;扫描件导入页数/字节/日页/并发/保留期按
   `KM_DOC_IMPORT_*` 调整;poppler/pdftoppm 仅保留页图渲染。
7. 连弩承接面后续项:负载分析报告项现以 JSON 结构化原文呈现,可读化渲染待做;
   advisory 误报分布观察后评估生成侧/eval 接入;pg_stat_statements 采集适配器与
   跨源对比另议;阈值预设模板与列标签覆盖率运营/自动推断待真实使用反馈。
8. 反问可点选项已立项在册(`2026-12-23-clarify-clickable-options`,0/10):agent
   输出结构化 `clarify_options`、响应纯增字段、web 渲染可点按钮;待实施指令。
9. 分支保护已配置:三仓 main required checks = kongming ci 12 腿 / liannu
   ci+js-bindings+supply-chain+jvm-go-bindings 16 腿 / muniu ci+security+codeql 10 腿,
   strict + 禁 force-push 与删除。**enforce_admins=false**:required checks 直推也卡
   (GH006),owner 直推工作流优先故放开,required checks 约束非管理员 actor;paths
   过滤的工作流不进 required(PR 不触发即 Expected 卡死合并)。若未来要对自己也硬卡
   CI,路径=PR 流或 rulesets 按规则配 bypass。

## 开放决策项

- X-01 已冻结:快照/命令/用量/注册/只读投影 wire 以锦官为准,本仓不单边改。`features`
  仅展示;缺失配额维度按未配置(0=不限)。
- 安全类快照按 ADR-0005 使用 last-known,不做时间硬过期;硬过期需单独 ADR 并评估停
  锦官即停服务的可用性。
- 管理台角色撤销窗口由 30m 绝对会话封顶;即时吊销需 Keycloak 会话绑定/introspection。
- 管理台未配置锦官外链地址:计费/共享控制入口直接移除,是否需要外链待部署口径。
- refresh cookie 作用域为 API 同源全路径;同源再挂其他应用前需复评。
- 图片价目已入快照契约,锦官未下发前 managed 只能静态 YAML;只读列表是否隐藏静态行
  待收敛。
- 同一快照内「租户改名并复用旧名且旧租户有引用」按 `tenant_identity_conflict` 拒绝,
  分批下发。
- 直连 LLM 事件边界:失败/0-token 不上报(事件无 status);无租户上下文的调用事件不带
  `tenantKey`;精排无 token 计量不进入。若需调用级观测,另立 `llm.calls` 指标并与锦官
  协调。
- 扫描件只走异步导入(pdftoppm+vision),旧入口无文本层 PDF 显式 400 指向导入;通用
  图片 OCR 走 vision。Neo4j 不引入(ADR-015),完整 GraphRAG 触发条件见 ADR-015/016;
  实体角色索引与跨文档桥接按 ADR-015 收窄形态引入,查询实体 join 路与部署开关不恢复。
- 导入日页预算采用严格预占,不做「允许负值」的本地余额语义;若后续增加货币钱包,再按
  可接受少量负值的口径单独设计。
- 问答响应 `fallback_type`:曾定为诊断字段不进用户契约,因评测无法识别澄清轮、调用方
  分不清反问与取数失败而改为纯增字段。
- 反问渲染成可点选项:已立项(`2026-12-23-clarify-clickable-options`)——agent 把候选
  归属/时间口径以结构化选项输出,问答响应纯增 `clarify_options`,web 渲染成可点按钮、
  点击即把选项文本作为下一轮问句(问句点名路径的放行逻辑已能识别)。待实施。
- 严格分不以提高数字为目标。2026-12-02 的差距包括提示词规则 3/9 与参考答案的
  投影形态差异;2026-12-08 的两条城市取值路径差异须单独确定业务含义。修改参考答案
  或投影规则都涉及口径决定。

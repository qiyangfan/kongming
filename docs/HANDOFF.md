# HANDOFF — 孔明(kongming)

> 只写下一棒需要的内容:当前口径与现值 / 常见坑与可复现配方 / 下一步 / 开放决策。
> 变更细节归 git log 与 `openspec/changes/archive/`;评测基线与逐题归因归
> `apps/api/evals/README.md`。

## 当前口径与现值

### 门禁与工具

- API 全量 2161 passed / 10 skipped(覆盖率 78.26%)、agent 全量 878 passed
  (覆盖率 88.16%);ruff/pyright/mypy/pylint/import-linter/deptry 全绿;
  `openspec validate --all --strict` 63/63(CLI 未全局安装,用
  `npx --yes @fission-ai/openspec@latest`)。契约产物由 `make contracts` 产出并入库,
  改路由/模型后必跑(二次导出须零漂移)。Web/Admin 全量门禁与完整 `make check`
  需要 pnpm,本机没有,未跑。
- 结构门禁走 pylint 默认阈值:模块 1000 行、类公有方法 20、局部变量 15、返回 6、
  语句 50。超限要拆模块或抽函数,不要用 disable 绕过(`rag/router.py` 因此拆出
  `doc_paging.py` 与 `doc_upload.py`)。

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
- 语音:工具参数缺失/畸形回退听写原话;单值/单行结果不追加表格提示;断句阈值 0.4、
  静默下限 2000ms;建立中挂断释放拨号锁。

### 检索与文档

- 生产父块窗口 top-20;复合问句按问号确定性分句(原问 + 最多 3 条子问),原问保留
  父块前 3,子问只走向量/全文并按父块 RRF 补足;跨文档子句再做文档内父块扩展(每文档
  看 3 个子块、补 1 个父块,整次扩展最多 2 个)。代词子句触发链接一跳与提及第三跳
  (未覆盖文档标题),均最多补目标父块/来源父块各 1。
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
  单句问句不触发分句与桥接;画像向量化/落库/回填失败只降级,不阻断文档入库。
- 实体角色索引与跨文档桥接(收窄形态,边界与重开条件见 ADR-015):迁移 0085 重建
  `rag.document_chunk_entities`(带 `role` 与角色 CHECK)并新增
  `rag.document_entity_jobs`,0086 补 `document_id` 索引;抽取角色化(锚点角色=运营商/
  注册号/型号/产品/合同号/组织),匹配键收敛企业法律后缀;上传/导入同事务登记作业,
  worker 领取、重试至上限 3、启动回收;就绪门禁=有锚点 + 无排队/执行中作业 + 子块
  覆盖 ≥0.3;触发条件=首轮命中未覆盖问句实体或问句带并列对比线索;邻居只跨文档、
  一跳、角色加权,标题行「编号 — 主体」作额外锚点并为其他文档各补一条标题父块。
  未配置抽取端点时行为与引入前一致;存量文档先跑 `scripts/enqueue_entity_jobs.py`。
  不恢复查询实体 join 路与部署开关,参数随代码固化(回退=revert)。
- 桥接锚点 df 口径:种子路与标题主体桥同用「出现的文档数 ≤ 已建索引文档数 25%」,
  且阈值不低于 2(跨文档桥接的最小形态)——语料不足 8 份时比例阈值会把所有锚点
  剔掉,图路径恒空却仍报「已启用」。
- 邻居路:配额 40,等权并入 RRF,多跳问句再给跨文档邻居保留提升名额(每文档至多 2、
  总量不超过 `top_k` 的一半,`top_k ≤ 6` 时同样生效)。A/B 结论见「下一步」第 11 条。
- 命中合并:原问命中在前、按引用键去重,总量硬上限 20;有补检时为补检预留 5 个名额,
  没用满的名额回填原问溢出部分。
- 提示预算:文档道与融合道都按 `prompt_budget(task)` 收敛——问句/数据结果面/槽位契约
  块不可切,文档块按命中次序从尾部裁剪并随 trace 下发;未裁剪时与无预算路径逐字
  一致;融合道不可切段本身超预算时回退纯数据答(与 doc_answer 的 LlmError 上抛语义
  不同)。净化、槽位契约与 sources 投影只认实际下发的块。
- 引用净化:负向断言分句内剥离合法键标记(分句时把句末标注并入前一分句,不挪动
  标记位置);数字别名兜底要求别名后是分隔符或结尾;全数字尾段且前缀不属于当前命中集里已知
  文档名/别名的业务编号原样保留,前缀是已知文档名的仍按非法键降级。
- 入库两条路径口径不同:同步上传 `content_hash=sha256(解析后文本)`、不写页元数据;
  异步导入 `content_hash=sha256(原始字节)`、写页/解析档/版本。导入只对自身写出的
  文档幂等跳过(按 `parser_version` 对齐,不跨入库方式比 hash);同步重传覆盖导入文档
  会清空页级数据。幂等跳过的重复上传/导入会补登记缺失的抽取作业行,但只在「该数据源
  整体还没有实体行」时;部分索引的存量文档走 `enqueue_entity_jobs.py` 回填。
- 作业回收:导入作业超 60 分钟无进展收敛为 FAILED/INTERRUPTED,实体作业同阈值回队
  重领,两者都按进程内活跃集排除(作业不心跳,长抽取被误回收会重领出第二次抽取)。
  实体作业终态写只改 RUNNING。
- 端点边界:文档/块列表 `limit`/`offset` 有界(缺省上限 1000 / 2000,越界 422,超限
  截断并告警);导入作业列表 `limit ≤ 200`、`offset ≥ 0`,越界 422;手动补抽抽取失败
  502 `DOC_ENTITY_FAILED`、本地落库失败 500 `DOC_ENTITY_PERSIST_FAILED`,都保留排队
  作业;上传与导入拒收含「 §」的文档名;画像别名整表读按 `document_id` 倒序取最新
  5000 行,超限截断并告警。
- 试跑观测:门禁未就绪原因分 `jobs_pending`(作业未清空,索引在变)与 `no_anchor`
  (无锚点角色实体,稳定态);试跑端点在门禁不通过时也补齐覆盖计数,主检索路径不查。
- 扫描件走异步导入(`pdf → pdftoppm → agent vision`),默认启用;vision 未配置时扫描页
  显式失败、文本页仍可用;Tesseract 已从主流程/配置/镜像删除。公开扫描语料
  public_scan 12 份完成来源/问答/表格 AI 复核,未经人工领域评审。
- 表说明召回前读结构图:图完整时向量/全文各多取一倍候选,剔除图管辖 schema 里已不是
  真实表的索引行再融合;不自动删行。

### SQL 问答口径(`sqlsemantic`/`sqlattribution`/`sqlamount`/`sqltimebasis`)

- 归属判定起点是被计数或聚合的事件/金额表;默认归属路径只在最短路径中选;归属不唯一
  时回答附口径说明(`insights` 的 quality 条目,不经模型);问句点名全部所用归属路径
  时放行,只点名其中一条不放行其余绕行;自愈耗尽仍绕行才反问候选路径。绕行表只作
  连接用途时原地换成默认路径,改写结果须过全部预检。
- 交易金额问句的聚合必须取金额角色表;查询里只有金额表而问句点名相连事件表的笔数/
  时间同样拦;定价口径不拦。自愈指令点名清单外表时,下一轮提示补该表结构。
- 确定性改写替换 SQL 时同步写回空的 `attribution_notes`;复合外键的修正方向写明每一列
  连接条件。

### 评测现值

- 检索三套主线题集:NTSB 19 题 @20(图开 0.807/0.526、图关 0.105/0.053,专用数据源
  `ntsb`)、K8s 63 题 @12 1.000/1.000、默认 28 题 @12 0.982/0.964。逐路 Recall、
  外部基准(MultiHop-RAG / SEC 8-K / 巨潮 / 内部手册)与逐题归因见
  `apps/api/evals/README.md`。
- 口径提醒:图路径收益取决于「具体锚点是否跨文档重复」——事故报告是决定性的,企业
  公告类是**小效应且部分不可区分于噪声**(配对 bootstrap 复核过),产品手册≈0;不要
  预期它在企业文档域带来可观提升。NTSB 题面是中文、语料是英文,增量几乎全由邻居路
  承担,与同语言语料的 +1.5pp 不是同一条件下的对照。
- SQL 评估:单轮 102(含加回的归属两可原题面 013/014/015)+ 多轮 16,宽松 102/102、
  严格 79/102、表命中 100/102;`accept_clarify` 以响应 `fallback_type=CLARIFY` 识别。
  文档问答 103 题来源命中 102/103(唯一 `neg_10` 为引用抽样波动,回答内容正确)。

### dev 库现状(本地评测残留,不要当成生产数据)

- 数据源与语料:`multihop` 609 篇、`sec8k` 364 篇、`cninfo` 200 篇、`ntsb` 38 篇、
  `foxess_cn` 47 篇(内部文档)、`foxess` 8 篇、`sakila` 10 篇;`default` 125 篇(含
  K8s 与默认评测语料)。
- 清理口径:`DELETE FROM rag.documents WHERE datasource_key='<key>'`(级联清块/页/
  实体/作业/画像/链接)再删 `public.sys_datasource` 同名行;内部语料(`foxess_cn`)
  评测完必须清。外部语料与题集不入库,只入库转换脚本。
- 迁移:dev 库在 0086(head)。**坑**:0085 的表结构此前被手工应用过,alembic 版本停在
  0084,直接 `upgrade head` 会撞表;已补 `ck_doc_entities_role`、把索引名对齐迁移
  命名并 stamp 到 0085 后再升级。别的环境若同样手工应用过,照此处理(先核对列/约束/
  索引,再 stamp)。

## 常见坑与可复现配方

- 评测栈:`/tmp/km-fix/start_eval_stack.py <main|lab> <on|off>` 起 18010/18011
  (临时目录,可能被系统清理)。`/auth/login` 已随 Keycloak 形态移除,评测用
  `KM_EVAL_ACCESS_TOKEN`;令牌用 `kongming.auth.tokens.issue` 配同一 RSA 对重签,
  密钥放 `/tmp` 被清会表现为全 401。
- 检索评测:`KM_EVAL_API_BASE` + `KM_EVAL_ACCESS_TOKEN` + `KM_EVAL_RETRIEVAL_DATASET`,
  `NO_PROXY=localhost,127.0.0.1` 必须固定(含 `[::1]` 会让 httpx 代理白名单解析失败)。
  harness 在图路径因 `jobs_pending` 停用时显式失败,不要拿降质数字当基线。
- 共享测试库 `kongming_test` 被别的 worktree 升到其迁移头时,本工作区 pytest 在 setup
  报 `No such revision`——改用独立库或重建,不要只改 `alembic_version` 留孤儿表。
- 并发跑 pytest 会互相污染共享测试库(fixture 的 TRUNCATE 死锁、identity 行被清导致
  401)——门禁串行跑。
- 共享 Postgres:`env-postgres` 已加 `init: true`;仍不要在容器内跑 `psql` 或用会提前
  关闭输出的管道(SIGPIPE 会让 postmaster 重启全部后端)。
- 参数同时出现在 `INSERT ... SELECT` 列表与子查询 `WHERE` 时,PostgreSQL 会报
  `inconsistent types deduced`——写显式 `CAST`。
- 「不阻断主流程」的 try/except 会吞掉 SQL 缺陷:降级/补登记路径必须有对应单测,
  否则静默失效。
- 语料转换脚本写前清空输出目录,并在报告里核对「语料目录文件数」——否则指纹算法
  变更后会重复上传整份语料(曾重复上传 1218 篇)。
- 大语料抽取成本参考:MultiHop-RAG 609 篇约 7.9 小时 / ¥6.6,跑全量前先定规模;
  SEC 采样脚本按 robots 允许路径抓取,须保留声明 User-Agent 与限速(每次请求间隔
  1.5 秒)。

## 下一步

1. 生产部署:secret store 注入 `KM_CONTROL_*` 与
   `KM_ADMIN_KEYCLOAK_CLIENT_SECRET`,目标 realm 复核管理台会话/角色;生产只允许
   Keycloak 服务 token。
2. 真实反代剩余:`/admin/*` 308、WebSocket Upgrade 与 `Sec-WebSocket-Protocol` 透传;
   确认 `KM_AUTH_COOKIE_SECURE`、可信代理头、登录限流、TLS/DNS。
3. GitHub Actions billing 解除后核对 codeql/ci/security 与分支保护。
4. 多模态:公开扫描语料已完成 AI/程序复核;当前无真实租户,人工领域评审仍待。配置
   目标环境 provider/页预算/保留期;不启用 `qwen3.8-max`。页预算严格预占,预算锁只
   覆盖「检查+预占」瞬态,不覆盖解析、vision、embedding。
5. 语音再出现「没受理」:先查文字事件日志是否有听写事件与 `ask_kongming` 调用;无
   听写事件需另立变更接入转写,有听写未调用工具则收紧模型行为或补确定性路由。环境
   噪声误打断时断句阈值回退 0.5(`END_OF_TURN_THRESHOLD`,不涉协议)。
6. 文档层扩题优先真实租户语料与中文扫描质量样本;不按单题调参。
7. 目标 API 镜像与本机镜像同源;扫描件导入页数/字节/日页/并发/保留期按
   `KM_DOC_IMPORT_*` 调整;poppler/pdftoppm 仅保留页图渲染。
8. 严格口径差距(宽松 102/102,严格 79/102)全是形态差异:生成侧多带 ID/过滤列、姓名
   拆列、月份按日期而非 `YYYY-MM`、gold 未指定排序而生成侧排了。要提严格分需改提示词
   规则 3/9 的投影口径或改 gold,二者都是口径决定,不做局部补丁。
9. 文档问答负例 `neg_10`:负向断言分句内的引用标记已确定性剥离,sources 随正文重算;
   正向相关分句的引用保留。回归判据按此口径,不依赖模型抽样。
10. 需评测复验才能动的遗留项(未做,避免未验证改动打穿现有基线):单轮
    `UNDERSTAND_SINGLE_SYSTEM` 补「原样保留地点/时间/主体限定词」纪律(须复跑 SQL 102
    题基线);跨文档标题匹配统一走 `normalize_link_key`(现为大小写敏感裸子串,须复跑
    三套检索题集);子问路 `expand_parent_ids_by_documents` 按跨文档信号门控;检索热
    路径三处整表 `list_documents` 改按候选文档名精确查询(租户文档上千后才是拐点)。
11. 邻居路权重与配额已 A/B 定案:邻居路不进 RRF、只经提升名额补入 → NTSB
    0.807/0.526 掉到 0.649/0.316,否决,维持「等权并入 RRF + 提升名额」;配额 200 → 40
    在 NTSB/K8s/默认/MultiHop-RAG(1,410 题)上逐字相同,multihop 邻居候选 201 → 41,
    已采纳 40,出现召回回落时回退单点常量。SEC 8-K/巨潮/内部手册三套未复测,下次跑
    评测时顺带核对。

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
- 反问渲染成可点选项:裁定做,另立变更——agent 把候选归属/时间口径以结构化选项输出,
  问答响应纯增 `clarify_options`,web 渲染成可点按钮、点击即把选项文本作为下一轮问句
  (问句点名路径的放行逻辑已能识别)。待 owner 下达落地指令。
- 严格分 79/102:不追。差距全是形态差异,来自提示词规则 3/9 的投影口径与 gold 口径;
  宽松(规格里的黄金指标)已 100%。改 gold 或改规则都是口径决定。

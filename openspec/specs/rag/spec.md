# rag 能力域

## Purpose

RAG 检索体系:文档上传 → embedding → pgvector 召回,替代 schema 硬编码提示。
覆盖:文档上传索引、三路混合召回(表说明向量 + 全文 + query_history)、知识库管理、成功 SQL 回写。

受影响权限层级: 接口级(system:rag:manage)+ 租户级(按 tenant 隔离检索)

## Requirements

### Requirement: 可扫描 Schema 枚举

系统 SHALL 提供按数据源枚举可扫描 schema 集合的管理端点
(`GET /system/rag/schemas?datasource_key=`,要求 system:rag:manage 权限 +
租户上下文白名单复校,携带 response_model)。集合与内省扫描同源同口径:
default 数据源 SHALL 返回 `[tenant_<租户key>, public]`;动态数据源 SHALL
返回 `[default_schema]`;datasource_key 不存在/禁用/不归属当前租户 SHALL
fail-closed 拒绝(同形,防 key 探测)。该集合为知识上传 schema 字段的唯一
候选来源,SHALL NOT 出现第三处独立计算(单一真理源)。

#### Scenario: default 数据源枚举

- GIVEN 管理员已登录且持 system:rag:manage,当前租户 key 为 sakila
- WHEN 请求 default 数据源的 schema 枚举
- THEN 返回 `["tenant_sakila", "public"]`

#### Scenario: 动态数据源枚举

- GIVEN 某动态数据源 default_schema 为 sales
- WHEN 请求该数据源的 schema 枚举
- THEN 返回 `["sales"]`

#### Scenario: 数据源不可用 fail-closed

- GIVEN 请求携带的 datasource_key 不存在/已禁用/不归属当前租户
- WHEN 请求 schema 枚举
- THEN 拒绝(同形,不区分具体原因,防 key 探测)

### Requirement: 文档上传索引链路

上传 Markdown 表说明(`## 表名` 二级标题切块),生成 embedding(2560 维)后幂等写入 rag.table_descriptions;重复上传覆盖更新(upsert);无权限或超限被拒。embedding 应由同一部署模型生成且维度固定为 2560,并用于表说明和历史问句召回。端点为 `POST /system/rag/documents/upload`(multipart),要求 system:rag:manage 权限 + 租户上下文(与 chat 域同构的 X-Tenant-Id 白名单复校)。上传来源 SHALL 标记 source_type=MANUAL_UPLOAD;embedding 输入文本 SHALL 为「表名 + 表说明 + 字段说明原文」的确定性拼接。支持扩展名:.md/.markdown/.txt(文本链路)。上传解析 SHALL 在表块数上限(默认 500)内——超限拒绝,防大文档切块风暴;上传属管理写操作,SHALL 落 sys_oper_log 审计(与业务同事务)。

#### Scenario: 上传表说明使用统一向量维度

- GIVEN 用户上传有效表说明且 embedding 服务可用
- WHEN 表说明被索引并随后参与召回
- THEN 写入的表说明向量和查询向量均为 2560 维

#### Scenario: 上传表说明 Markdown 成功索引

- GIVEN 用户已登录,角色有 system:rag:manage 权限,当前租户为 sakila
- WHEN 上传含「## customer」表说明的 Markdown
- THEN 按 `##` 切分解析出表块,生成向量写入 rag.table_descriptions(tenant/datasource/schema/table 四维)
- AND 返回 200 + 落库表名列表

#### Scenario: 同表重复上传覆盖更新(幂等)

- GIVEN table_descriptions 已有 customer 表记录(同租户同数据源同 schema)
- WHEN 再次上传含 customer 的文档
- THEN 触发唯一约束后改走 UPDATE,更新说明/示例/向量/全文索引/时间戳,不产生重复行

#### Scenario: 无权限用户上传被拒

- GIVEN 用户角色无 system:rag:manage 权限
- WHEN 上传
- THEN 返回 403

#### Scenario: 上传内容过大被拒

- GIVEN 上传文本类文档 > 1MB(配置上限)
- WHEN 上传
- THEN 返回 400(文档过大)

#### Scenario: 表块数超限被拒

- GIVEN 上传文档解析出超过表块数上限(默认 500)的 `##` 表块
- WHEN 上传
- THEN 返回 400(表块数超限),不写入知识库,不触发 embedding

### Requirement: 上传数据源与 schema 写入校验

datasource_key SHALL 通过存在+启用+归属当前租户校验(不满足即 fail-closed 同形拒绝,防 key 探测);表单 schema_name SHALL 双闸校验——先过 PG 标识符语法校验(`^[a-z_][a-z0-9_]{0,62}$`,与 datasource 域 default_schema 同一规则),再校验其属于该数据源的可扫描 schema 集合(与内省扫描同源同口径,见「可扫描 Schema 枚举」),越界即 400 `SCHEMA_NOT_ALLOWED`,不落库——写边界 fail-fast,防拼错 schema 静默毒化召回。文档标题解析出的表名/schema SHALL 小写折叠(PG 未加引号标识符语义)。知识条目以 (tenant_id, datasource_key, schema_name, table_name) 四元唯一(baseline 既定形态,与召回过滤维度对齐),重复上传按四元覆盖更新。

#### Scenario: 上传对 datasource_key 校验 fail-closed

- GIVEN 上传请求携带的 datasource_key 不存在/已禁用/不归属当前租户
- WHEN 上传
- THEN 拒绝(同形,不区分具体原因,防 key 探测)

#### Scenario: schema_name 非法标识符被拒

- GIVEN 上传表单 schema_name 含大写/引号/空白等不匹配 `^[a-z_][a-z0-9_]{0,62}$` 的形态
- WHEN 上传
- THEN 返回 400,不落库(防畸形值直达 LLM 提示层)

#### Scenario: schema_name 不在可扫描集合被拒

- GIVEN 上传表单 schema_name 语法合法但不在该数据源可扫描集合(如 default 源填 `tenant_others`、拼错的 `tenant_sakila1`)
- WHEN 上传
- THEN 返回 400 SCHEMA_NOT_ALLOWED,不落库(写边界拦截,错误不上置到提问期)

#### Scenario: 表名小写折叠幂等

- GIVEN 先后两次上传 `## Customer` 与 `## customer` 表块(其余内容一致)
- WHEN 落库
- THEN 解析为同一表名,第二次走 UPDATE 覆盖,不产生重复行

#### Scenario: 切块解析失败被拒

- GIVEN 上传的 Markdown 不含任何 `## 表名` 形态二级标题
- WHEN 解析
- THEN 返回 400(提示分块格式要求),不写入知识库

### Requirement: 上传文件名 PII 检测

上传文件名(doc_name)SHALL 过 PII 检测(护栏 pii_* 规则集),命中敏感信息(身份证号/手机号等)即 400 拒绝——拒绝优于脱敏(脱敏后名可能撞 uq_documents_tdq 唯一键);数字命名的正常文件(订单号等)按既有 bankcard 19/20 前缀排除口径不误拒。

#### Scenario: 文件名含 PII 被拒

- GIVEN 上传文件名为「王五_11010119900101123X_简历.md」
- WHEN 上传
- THEN 返回 400(文件名含敏感信息),不落库

#### Scenario: 数字文件名不误拒

- GIVEN 上传文件名为「orders_20260825_export.md」(纯日期/订单号形态数字)
- WHEN 上传
- THEN 正常索引(PII 规则不误伤)

### Requirement: 三路混合召回

retrieve 链路经控制面 `POST /internal/rag/retrieve`(内部令牌,Agent 面回调)
执行三路召回:①表说明向量召回(pgvector 余弦 topK,默认 5)②表说明全文检索
(tsvector,plainto_tsquery + ts_rank,BM25 近似)③query_history 历史成功 SQL
问句向量召回;①②两路用 RRF(Reciprocal Rank Fusion,k=60)融合排序后取
topK;③为独立强 few-shot 通道,SHALL NOT 参与融合。三路召回均 MUST 强制
tenant + datasource_key 双过滤。

#### Scenario: 表说明向量召回
- GIVEN 租户已有 customer/film/rental 表说明(已向量化)
- WHEN Agent retrieve 节点收到问句「查询所有客户」
- THEN 经控制面 /internal/rag/retrieve(内部令牌)做向量召回 topK(默认 5)
- AND customer 表说明相似度最高

### Requirement: 召回降级与缓存失效

embedding 服务不可用时 SHALL 降级为仅全文路(不阻断);检索上下文缓存
(Redis)SHALL fail-open——缓存不可用按未命中处理。知识写操作(上传/删除/
编辑表说明/fetch-metadata/reindex)后 SHALL 精确失效对应 tenant+datasource
的检索缓存。

#### Scenario: 各路空命中降级

- GIVEN 某租户知识库为空(新租户)
- WHEN 召回
- THEN 对应路返回空,RRF 融合退化为可用路,不报错
- AND 表说明两路(向量+全文,全文按 AND 与内容词兜底两轮均零命中计)均
零命中时 retrieve 节点回退实时内省兜底
(见 nl2sql-agent 域「Schema 智能选取」),不降级为空提示

#### Scenario: embedding 服务不可用降级全文路

- GIVEN Agent 面 embedding 端点超时/失败
- WHEN 召回
- THEN 向量路与历史路返回空,全文检索路照常执行,不报错不阻断

#### Scenario: 知识写操作后缓存精确失效

- GIVEN 同一问句的检索上下文已缓存(命中返回)
- WHEN 该租户该数据源发生知识写操作(上传/删除/fetch-metadata/reindex)
- THEN 对应缓存被精确失效(仅目标 tenant+datasource 范围),下次召回重建;
其余租户/数据源缓存不受影响

### Requirement: 实体别名参与召回与注入

实体别名(alias) SHALL 参与召回与注入:embedding/tsv 文本拼入 alias(用户
业务称谓命中 alias 提升召回;alias 命中覆盖保留时,tsv/embedding 以生效
别名(=既有别名)同源重算,派生检索文本不得与 alias 列脱钩);schema_hint
表说明段拼装带 alias(表头行形态 `表名(别名)(列…) -- 表说明`,generate 与
summarize 共享该段,不再单开别名段)。

#### Scenario: 业务称谓经别名命中召回
- GIVEN goods 表说明 alias=「商品表」(已向量化拼入)
- WHEN 提问「商品表有多少种商品」
- THEN goods 表说明被命中召回;schema_hint 含「goods(商品表)」形态

#### Scenario: 精确表名经全文检索修正排序
- GIVEN 有「bed_bath_table」表说明,纯向量召回因语义偏移不准
- WHEN 提问「查询 bed_bath_table 数据」
- THEN 全文检索路精确命中该关键词
- AND RRF 融合后该表排名优于纯向量召回

### Requirement: 历史成功 SQL 作为强 few-shot

query_history 历史成功 SQL 问句向量召回为独立强 few-shot 通道,SHALL NOT
参与 RRF 融合;其样本喂给 generate 节点的优先级 SHALL 高于表说明内嵌示例
与 sample_queries(人类验证过的成功 SQL 置信度高)。

#### Scenario: 历史成功 SQL 作为强 few-shot
- GIVEN query_history 有「查询客户邮箱」的成功 SQL
- WHEN 新提问「客户邮箱列表」(语义相似)
- THEN query_history 路召回该 SQL,作为强 few-shot 喂给 generate 节点(优先级高于 sample_queries)

#### Scenario: 跨租户+跨数据源隔离
- GIVEN sakila 与 olist 租户/数据源都有同名表说明
- WHEN sakila 上下文召回
- THEN 三路召回都强制按 tenant + datasource_key 双过滤,不返回他租户/他数据源内容

### Requirement: 全文分词配置可配与写读同配置

全文检索路的分词配置 SHALL 为部署级可配项,缺省 `simple`(与既有行为逐字
一致,零回归);配置值 SHALL 为白名单枚举(至少含 `simple` 与 `zhparser`),
MUST NOT 透传白名单外的任意标识符。全文向量的写入与检索 SHALL 使用同一
配置(写读同配置,单一配置单源);配置目标在库不可用(如扩展未安装)时
SHALL fail-closed 拒启并明示缺项——MUST NOT 以降级到其他配置的方式静默
启动(降级会与存量全文向量错配)。配置变更后,存量全文向量 SHALL 经既有
重建链路重算生效(重扫/重建索引流程不变);检索上下文缓存 SHALL NOT 跨
配置复用——配置变更生效后,变更前的缓存条目 MUST NOT 参与命中。

#### Scenario: 缺省 simple 零回归

- GIVEN 部署未配置全文检索配置
- WHEN 全文路写入与检索执行
- THEN 分词词法、排序与得分量纲与配置化之前逐字一致(simple 下中文整句
成单词条,AND 与兜底谓词等价,零额外往返)
- AND 多词条问句的内容词兜底为查询语义全局变更,不分配置(此前 AND 零
命中的问句可能经兜底轮产生命中,此为 112 修复目的而非回归)

#### Scenario: 中文分词命中

- GIVEN 全文检索配置为 zhparser(扩展已安装),表说明含「客户信息表」
- WHEN 中文问句「查询所有客户」进入全文路(切『查询/所有/客户』)
- THEN AND 轮因「查询」「所有」不在该表说明词条中而零命中,内容词兜底轮
以「客户」词条命中该表说明(不再整句匹配零命中)

#### Scenario: 虚词断裂问句经内容词兜底命中

- GIVEN 全文检索配置为 zhparser,表说明含「影片信息表」
- WHEN 中文问句「有多少部影片」进入全文路(切『有/部/影片』)
- THEN AND 轮零命中,内容词兜底轮以『影片』词条命中该表说明——自然问句
不因虚词/量词词条断裂而全文路归零

#### Scenario: 单字词条不参与兜底轮

- GIVEN 全文检索配置为 zhparser,若干表说明仅含问句的单字词条(如问句中的
『有』『部』)
- WHEN 该问句进入全文路且 AND 轮零命中
- THEN 兜底轮不因单字词条产生任何命中(内容词过滤生效,变更 111 的噪声
源被谓词排除)

### Requirement: 全文检索查询语义 AND 优先与内容词兜底

全文检索路的查询语义 SHALL 为「AND 优先、内容词兜底」:问句经配置分词切
词条后先以全词条 AND 匹配;AND 零命中时 MUST 降级为**内容词兜底轮**——仅
长度 ≥2 的词条(内容词)参与任一词条匹配(EXISTS),单字词条(『有』『部』
类虚词/量词,已知高频噪声源)MUST NOT 参与兜底轮;**无差别任一词条兜底
形态 MUST NOT 采用**(变更 111 曾实施该形态;其当时的评估差异经查证为
评估栈日配额耗尽事故而非召回质量信号——勘误见 evals/README——但无差别
形态让全部单字词条进入召回匹配、噪声面无界,已被本变更的内容词形态取代
并规范排除)。兜底轮排序与得分 SHALL 沿用同量纲 ts_rank(召回闸门判据
不变),AND 有命中时 MUST NOT 混入仅兜底轮可达的条目(兜底只发生在零命中
轮)。检索上下文缓存键 SHALL 纳入查询语义版本段——查询语义变更生效后,
变更前的缓存条目 MUST NOT 参与命中。

#### Scenario: AND 有命中时不放大混入

- GIVEN 表说明 A 含问句全部内容词词条,表说明 B 仅含其中单一内容词词条
- WHEN 问句进入全文路且 AND 轮有命中
- THEN 返回 AND 轮结果(含 A),B 不经兜底轮混入(兜底仅发生在 AND 零命中时)

#### Scenario: 虚词断裂问句全文路零命中为已知边界

- GIVEN 全文检索配置为 zhparser,某表说明与问句的任何长度 ≥2 词条均不相交
- WHEN 该问句进入全文路
- THEN AND 轮与内容词兜底轮均零命中,全文路不产生该表说明命中(已知边界:
兜底限内容词,单字词条不参与;向量路仍可命中)

#### Scenario: 配置不可用拒启

- GIVEN 部署配置全文检索配置为 zhparser 但扩展未安装
- WHEN 控制面启动
- THEN fail-closed 拒启并报缺项(不降级、不静默)

#### Scenario: 白名单外配置拒绝

- GIVEN 部署配置全文检索配置为白名单外标识符
- WHEN 控制面启动
- THEN fail-closed 拒启并报配置非法(标识符不进入任何 SQL)

#### Scenario: 配置变更后缓存不跨配置

- GIVEN 全文检索配置从 simple 切到 zhparser 且缓存中有旧配置条目
- WHEN 切换生效后同问句召回
- THEN 旧配置缓存条目不参与命中(键含配置,按新配置重建)

#### Scenario: 查询语义升级后缓存不串味

- GIVEN 同一部署先以 AND-only 查询语义写下的检索上下文缓存条目仍在 TTL 内
- WHEN 查询语义升级为「AND 优先、内容词兜底」后同问句召回
- THEN 旧条目不参与命中(键含查询语义版本段,按新语义重建)

### Requirement: 知识条目按团队可见集合过滤

知识条目可见集合 SHALL 为「租户公共条目(team 归属为空)∪ 调用者所在
团队的条目」:三路召回的条目过滤 MUST 叠加该可见集合,非成员团队的条目
MUST NOT 进入召回、注入与任何提示段。检索上下文缓存键 SHALL 纳入调用者
团队维度(团队集合的确定性指纹):不同可见集合的调用者 MUST NOT 命中彼此
的缓存条目;用户团队关系变化后,新召回 MUST 反映新可见集合。生产召回
链路(agent 检索回调)SHALL 透传调用者身份(可选 user_id,缺省不携带=
纯公共形态,既有负载零回归)——团队条目在 chat 问答链的可达性按本可见
集合判定。

#### Scenario: 团队条目成员可召回

- GIVEN 表知识 K 归属团队 T,用户 A 是 T 成员、用户 B 不是
- WHEN A 与 B 分别经生产问答链(agent 检索回调携带调用者身份)以同问句召回
- THEN A 的召回可命中 K,B 的召回不出现 K(公共条目不受影响)
- AND 回调缺省不携带身份时(旧版 agent)按纯公共形态召回,零回归

### Requirement: 历史路按来源可见集合过滤

历史 few-shot 路(query_history)SHALL 与知识条目同判据:样本行携带来源
可见集合(回写/晋升时调用者的团队集合,空=公共),非成员 MUST NOT 经历史路
接收团队口径 SQL。旧版未经过可见集合校验的存量样本 MUST NOT 参与召回,
由后续回写重新验证可见集合后恢复召回。

#### Scenario: 未验证存量样本不参与召回

- GIVEN 旧版本写入的 query_history 行未经过可见集合校验,且 visible_teams 为空
- WHEN 任意用户触发历史路召回或查看历史样本概况
- THEN 该行不进入历史 few-shot,也不计入可召回样本概况
- AND 同题成功回写重新验证可见集合后,该行按新来源恢复召回

#### Scenario: 历史样本不跨可见集合

- GIVEN 团队 T 成员 A 的问句成功执行,其 SQL 回写 query_history(样本来源
  可见集合=A 所在团队)
- WHEN 非 T 成员 B 以语义相近问句召回
- THEN 该 SQL 不进入 B 的历史 few-shot 提示段;A 与公共样本召回不受影响

#### Scenario: 缓存不跨可见集合

- GIVEN 用户 A(团队 T 成员)某问句的检索上下文已缓存(含 K)
- WHEN 用户 B(非 T 成员)以同问句召回
- THEN B 不命中 A 的缓存条目(按 B 的可见集合重建,无 K)

#### Scenario: 团队关系变化即时生效

- GIVEN 用户 A 刚被移出团队 T(A 的缓存条目仍含 T 条目)
- WHEN A 再次召回
- THEN 新召回不含 T 条目(团队关系变化反映到可见集合与缓存键)

### Requirement: 关系感知召回扩展

召回主结果(三路 RRF 融合 + 047 继承路合并)确定后,系统 SHALL 按该租户+数据源内
**已声明**的表关系做**一跳扩展**:凡与任一已召回表存在关系行(introspection 与
manual 两类同权)的表,补入召回集。扩展 SHALL NOT 猜测关系——关系行不存在即
零扩展(与语义层「无 FK 库不猜测」同口径)。扩展 SHALL 缺省开启,并 SHALL 可经
配置整项关停。

#### Scenario: 关联表被扩展补入

- GIVEN 召回集含 `sakila.customer`,且存在声明关系 `sakila.customer → sakila.rental`
- WHEN 问句命中 customer 但未提及 rental,扩展开启
- THEN `sakila.rental` 补入召回集,追加在 schema_hint 尾部,relations_hint
  携带该 JOIN path

#### Scenario: 无关系库零扩展

- GIVEN 业务库无任何外键约束且无手工关系,introspection 未产生关系行
- WHEN 任意召回
- THEN 扩展集为空,输出与关停形态逐字一致(不猜测关系)

#### Scenario: 整项关停零回归

- GIVEN 扩展经配置关停
- WHEN 与开启前同问句召回
- THEN schema_hint / relations_hint / 响应信封逐字一致(零行为变更)

### Requirement: 关系扩展的补入形态与预算

扩展表 SHALL 去重(已在召回集内的表不重复补入)、SHALL 受可配上限于约(缺省 2)
约束、SHALL 追加在 schema_hint 的**尾部**;扩展条目 SHALL 与主召回条目同形态
(`schema.table(alias)(列…)`),SHALL NOT 新增段落类型或标记(Agent 侧解析与 080
预算截断逻辑零改;预算超限时按既有尾部丢弃方向先裁扩展,主召回不受影响)。
扩展生效后,召回响应内的 relations_hint 收窄基准 SHALL 同步扩展为
「主召回 ∪ 扩展」集合——扩展表 SHALL 携带其 JOIN path 一并注入(不带路径的
扩展表对生成无增益,只是稀释)。

#### Scenario: 上限与去重

- GIVEN 某召回表声明了 5 条关系,扩展上限为 2
- WHEN 扩展执行
- THEN 仅补入 2 张未在召回集内的表;已在召回集内的关系目标不占额度、不重复追加

#### Scenario: 扩展表带 JOIN path

- GIVEN 扩展补入了 `sakila.payment`
- WHEN 召回响应组装
- THEN relations_hint 覆盖 `sakila.payment` 与召回表的 JOIN path(收窄基准含
  扩展表),而非仅主召回表两两

### Requirement: 关系扩展的可观测与降级

trace SHALL 记录本轮扩展的表与经由关系(SHALL NOT 静默);召回试跑端点 SHALL
透出扩展明细(补入的表、经哪条关系补入、扩展后表集合),零副作用纪律
(不改配置/不落库/不触发缓存失效)不变。关系查询失败或扩展端口未注入时,
SHALL 降级为无扩展并继续召回主链路(与既有语义段降级同口径),SHALL NOT
阻断问答、SHALL NOT 以错误终态返回。

#### Scenario: 试跑透出扩展明细

- GIVEN 管理员持有 system:rag:manage,某问句会扩展 1 张表
- WHEN 调用召回试跑端点
- THEN 返回扩展表名、经由关系、扩展后表集合;试跑前后缓存/配置/审计零写入

#### Scenario: 扩展失败不阻断

- GIVEN 关系查询抛异常(如关系表尚未迁移)
- WHEN 召回执行
- THEN 按无扩展完成召回并告警,问答链路不中断、不以错误终态返回

### Requirement: 关系写路径的召回缓存失效

召回输出依赖关系数据,故关系写路径(introspection upsert、手工关系增删、
数据源删除级联清理)SHALL 在提交后失效该租户+数据源的全部检索上下文缓存;
未失效时,关系改动在缓存 TTL 窗口内不可见(用户感知为「配了却没变化」的
静默失效)。

#### Scenario: 关系写后召回即时生效

- GIVEN 已缓存某问句的检索上下文(含上一次无扩展的结果)
- WHEN 管理员手工新增一条涉及该召回表的关系
- THEN 该租户+数据源的检索上下文缓存被失效,下一轮同问句召回立即反映新关系
  (不等待 TTL 过期)

### Requirement: PDF/Word 文档解析(扩展上传格式)

上传格式扩展支持 PDF/Word(仅 .docx;旧 .doc 二进制格式不支持),解析为
纯文本后复用 `## 表名` 切块 → embedding → upsert 链路;加密/损坏或超大文件
被拒。解析 SHALL 与上传主链路同一权限/租户/datasource/schema 校验与表块数
上限;解析为 CPU 密集操作,SHALL 在工作线程执行不阻塞服务事件循环。

#### Scenario: 上传 PDF 解析成功并索引
- GIVEN 用户有 system:rag:manage 权限
- WHEN 上传含表说明文本的 .pdf
- THEN 服务端解析为纯文本,复用切块→embedding→upsert 链路,结果与 Markdown 上传一致

#### Scenario: 加密/损坏文件解析失败报错
- GIVEN 上传的 PDF 加密或损坏
- WHEN 解析异常
- THEN 返回 400(含原因),不写入知识库

#### Scenario: 超大文件被拒
- GIVEN 上传文件 > 10MB(PDF/Word 上限,含格式开销大于 Markdown 的 1MB)
- WHEN 上传
- THEN 返回 400(文件过大)

### Requirement: 知识库管理

提供当前租户知识条目的列表查询与删除(硬删);列表与删除端点均 SHALL 要求
system:rag:manage(与页面守卫、同域写操作权限口径一致)。列表
`GET /system/rag/tables`(分页 + 可选 datasource_key 筛选,按更新时间倒序,
不返回向量与全文索引列);删除 `DELETE /system/rag/tables/{id}`,删除后触发
检索缓存失效,后续召回不再命中,并落 sys_oper_log 审计(与业务同事务——
与 fetch/reindex 同域同口径)。重建索引(reindex)能力归 knowledge 域立约
(见 knowledge spec「reindex(按数据源重建)」requirement)。

#### Scenario: 列出当前租户的表说明
- GIVEN 用户已登录且持有 system:rag:manage
- WHEN 分页查询知识列表
- THEN 返回当前 tenant(+可选 datasource 筛选)的条目(table_name/table_comment/source_type/updated_at)
- AND 不返回向量与全文索引列

#### Scenario: 删除某表说明
- GIVEN 用户有 system:rag:manage
- WHEN 删除某条
- THEN 硬删该行,后续召回不再命中,落 sys_oper_log 审计

#### Scenario: 越租户删除被拒
- GIVEN 知识条目归属其他租户
- WHEN 删除
- THEN 拒绝(同形 404,不暴露他租户条目存在性)

#### Scenario: 重建索引
- GIVEN 知识有数据但向量过时(如换 embedding 模型后)
- WHEN 触发重建索引
- THEN 按知识域 reindex 立约执行:清空当前租户+数据源全部条目并重新扫描
   (含润色),重新生成向量更新(行为契约见 knowledge 域)

### Requirement: 知识条目团队归属治理

知识条目 SHALL 支持团队归属治理:归属为空=租户公共(既有行为),或指向
当前租户内真实团队。写操作(上传/编辑/归属变更/删除)对团队条目 SHALL
额外校验操作者为该团队 OWNER/MEMBER,非成员按 404 同形拒绝(不暴露条目
存在性);列表 SHALL 仅呈现公共条目与操作者所在团队条目。归属变更
(公共 ⇄ 团队)SHALL 落操作审计并失效检索缓存;团队被删除时其条目 SHALL
公共化(归属置空)并落审计——知识资产不因团队解散丢失。同表知识 SHALL
保持单一实例(唯一键不含归属维度):归属转移为原位变更,MUST NOT 产生
公共/团队双版本。

#### Scenario: 非成员写团队条目 404 同形

- GIVEN 条目 K 归属团队 T,操作者持知识管理权限但非 T 成员
- WHEN 编辑/删除/归属变更 K
- THEN 404 同形拒绝(不暴露存在性),条目不变

#### Scenario: 归属公共化即时生效

- GIVEN 团队 T 被删除,其名下表知识 K 归属置空(公共化,审计可查)
- WHEN 任意租户用户召回
- THEN K 按公共条目可见

#### Scenario: 归属变更审计与缓存失效

- GIVEN 管理员(团队 OWNER)把公共条目 K 变更为团队 T 专属
- WHEN 变更提交
- THEN 落操作审计,该租户+数据源检索缓存被精确失效,非 T 成员的后续
  召回不再命中 K

### Requirement: 成功 SQL 回写 query_history

查询链路最终判定成功(status=SUCCESS)的查询 SHALL 回写 rag.query_history
(tenant/datasource/question/sql_text/embedding)——时机为查询链路完成最终
判定后(chat 域消息落库路径);question SHALL 取用户原始问句(与审计口径
一致);成功判定不依赖结果行数(空结果的成功查询同样回写)。失败/拦截查询
SHALL NOT 回写,避免错误 SQL 被召回;回写失败不阻断主流程(独立事务边界,
仅告警)。

回写 SHALL 幂等治理(消重复沉淀):(tenant, datasource_key, question) 同键
重复回写 SHALL 覆盖该行(保留最新成功 SQL,不新增行)——同题多行会重复占据
few-shot 召回位;embedding 计算失败时 SHALL 保留该行旧向量(旧向量语义仍
有效,清空会使该行退出向量召回)。每 (tenant, datasource_key) 维度 SHALL
维持总量上限(超出时淘汰 created_at 最旧行)。

#### Scenario: 成功查询自动回写

- **GIVEN** 用户提问成功(status=SUCCESS,含零行结果的成功查询)
- **WHEN** 查询链路完成最终判定
- **THEN** 同步回写 query_history(tenant, datasource_key, question=原始问句, sql_text, status=SUCCESS, embedding 复用问句向量缓存,不二次调用 embedding)
- **AND** 回写失败不阻断主流程(仅告警日志)

#### Scenario: 失败/拦截查询不回写

- **GIVEN** 查询失败或被拦截
- **WHEN** 查询链路完成最终判定
- **THEN** 不回写 query_history(只记成功 SQL,避免错误 SQL 被召回污染 few-shot)

#### Scenario: 同题重复回写幂等覆盖

- **GIVEN** 同一 (tenant, datasource_key, question) 已有成功回写行
- **WHEN** 该题再次成功回写(如反馈纠错后重查、原 SQL 再次成功)
- **THEN** 覆盖既有行(sql_text 更新为最新成功 SQL),行数不增长
- **AND** embedding 计算失败时保留旧向量,不清空

#### Scenario: 总量上限淘汰

- **GIVEN** 某 (tenant, datasource_key) 维度回写行数达到上限
- **WHEN** 新回写写入
- **THEN** 淘汰该维度 created_at 最旧行,总量不超上限

### Requirement: 召回响应纯增语义段组装

/internal/rag/retrieve 在三路召回结果之外 SHALL 追加组装语义段(semantic-layer spec):relations_hint——仅取本次召回表集合(schema_hint 命中的表)两两之间的启用关系,按「左表 JOIN 右表 ON 键」文字描述;metric_hints——问句命中 business_terms 或 metric_name 的启用指标 top-5(含 metric_name 与 sql_template 文字)。两段拼入响应纯增字段;无命中时为空串,不改变既有 schema_hint/history_sql 的任何语义。

#### Scenario: 关系段只含召回集合

- GIVEN 数据源有 20 张表关系,本次召回命中 2 表
- WHEN 组装响应
- THEN relations_hint 仅含该 2 表之间的关系行

#### Scenario: 指标段按问句命中

- GIVEN 启用指标「复购率」business_terms 含「复购」
- WHEN 问句含「复购」
- THEN metric_hints 含该指标名与口径文字

#### Scenario: 无语义数据零影响

- GIVEN 该租户+数据源无关系与指标
- WHEN 召回
- THEN 响应 relations_hint/metric_hints 为空串,schema_hint/history_sql 语义不变

### Requirement: 反馈纠错样本来源受控召回

历史 SQL few-shot SHALL 区分真实执行成功样本、反馈纠错样本和来源未知的存量样本。执行成功样本保持现有 tenant + datasource 隔离与同问句幂等覆盖语义。反馈纠错样本 SHALL 仅在来源反馈状态为 ADOPTED 时可召回;PENDING、REJECTED、DISMISSED、重新提交待处置的反馈样本以及来源无法证明的 LEGACY 样本 SHALL NOT 进入提示词。

执行成功样本和反馈纠错样本 SHALL 使用互不冲突的身份键。同问句存在启用反馈样本时,历史路 SHALL 优先返回最近一次采纳的纠错 SQL;否则 SHALL 返回最近一次执行成功 SQL。一次召回对同一原始问句最多返回一条 SQL。

反馈样本状态变化提交后,RAG SHALL 精确失效目标 tenant + datasource 的检索上下文缓存;缓存不可用时遵循既有 fail-open 与 TTL 边界。

#### Scenario: 反馈未采纳时不召回

- GIVEN correctedSql 对应反馈状态为 PENDING、REJECTED 或 DISMISSED
- WHEN 历史 SQL 路召回
- THEN correctedSql 不进入 few-shot

#### Scenario: 同问句反馈样本优先

- GIVEN 同一问句同时存在执行成功样本与已采纳反馈样本
- WHEN 历史 SQL 路召回
- THEN 返回最近一次采纳的纠错 SQL,且同一问句至多一条

### Requirement: 问题驱动的召回相关度闸门

RAG 召回 SHALL 支持问题驱动的相关度闸门,且闸门 SHALL 恒以裁剪形态生效
(不过闸整路裁掉后重融合,无关闭/影子形态;零知识数据源自动旁路,见下)。
判据 SHALL 落在各路原生相似度上(向量路=余弦相似度,全文路=检索得分),
SHALL NOT 以 RRF 融合分充当相关度判据(融合值由命中路数与名次决定,与相似度无关)。闸门判据为双条件:`(过闸命中数 ≥ min_count ∧ 该路 top1 ≥ 该路阈值)` 或 `(过闸命中数 ≥ min_count ∧ 前 N 均值 ≥ 次级阈值)`。阈值 SHALL 按路独立可配(量纲不共用);命中数为 0 的路 SHALL NOT 参与判定(零命中不投票)。全路零命中或全部不过闸时 SHALL 维持既有"知识不足"路径,不新增终态、不改响应信封。

#### Scenario: 单条差一点但多条印证时放行

- GIVEN 某路 top1 未达首档阈值,但前 N 均值达次级阈值且命中数满足 min_count
- WHEN 闸门判定
- THEN 该路过闸(专治"单条差一点、多条互相印证"的真实相关形态)

#### Scenario: 零命中不投票

- GIVEN 某路零命中
- WHEN 闸门判定
- THEN 该路不参与判定,SHALL NOT 被判为"低相关"

#### Scenario: 融合分禁作相关度

- GIVEN 单路首位命中(1/61≈0.0164)与双路并列末位(2/65≈0.0308)
- WHEN 对比融合分
- THEN 后者数值更高但相关性更弱——融合分 SHALL NOT 作为相关度阈值

#### Scenario: 恒裁剪无关闭形态

- GIVEN 部署未配置任何闸门模式类环境变量(机制已收编,无此配置)
- WHEN 知识在位的低相关问句召回
- THEN 不过闸的路被整路裁掉后重融合,走既有「知识不足」路径(无开关可关)

### Requirement: 零知识数据源闸门旁路

闸门 SHALL 覆盖进入提示词的全部召回路——含 047 多轮继承路(上轮问句独立召回路):「多轮依赖表」是继承机制的存在理由,SHALL NOT 构成 relevance 豁免,junk 依赖表与 junk 主路命中同样稀释提示词。闸门触发、各路分数分布、被裁命中数与生效阈值 SHALL 可观测,SHALL NOT 静默降质。零知识数据源 SHALL 自动旁路闸门(零命中源于「无知识」而非「低相关」,裁剪会误杀内省回退可答题),旁路 SHALL 在 trace 如实标注。

#### Scenario: 零知识数据源自动旁路

#### Scenario: 零知识数据源自动旁路

- GIVEN 数据源无任何知识条目
- WHEN 召回执行
- THEN 闸门整路旁路(不裁剪),trace 如实标注旁路原因(零知识≠低相关),
  内省回退可答题不被误杀

### Requirement: 召回试跑

系统 SHALL 提供管理台只读试跑端点(输入问题+可选数据源;返回三路命中及各自原生分、融合分、双条件判定结论)。试跑以当前生效阈值为判定基准,SHALL 零副作用:不修改配置、不落库、不触发召回缓存失效。权限复用既有知识管理权限点,不新增权限点。试跑 SHALL 与主链路召回共用同一判定纯函数(同源),使"上传表说明后能否被召回"可在上传后立即验证,不等真实流量。试跑响应 SHALL 如实区分「判定完成」与「闸门旁路(零知识)」两种形态,SHALL NOT 以裁剪结论冒充旁路形态。

#### Scenario: 试跑与主链路同源

- GIVEN 同一问题
- WHEN 分别经试跑端点与主链路召回
- THEN 三路命中与原生分一致(同一判定纯函数)

#### Scenario: 试跑零写入

- GIVEN 一次试跑调用
- WHEN 调用完成
- THEN 配置、审计、召回缓存均零写入

### Requirement: 召回响应携带结构化 Schema 图

`/internal/rag/retrieve` 的响应 SHALL 在既有 `schema_hint` 之外追加纯增的
结构化 Schema 图:表、列、主键、外键边、可确定的表角色及其来源。图 SHALL NOT
包含连接凭证或连接地址。图无法组装时,响应 SHALL 保持既有字段与语义,缺失
图不构成召回失败。

#### Scenario: 召回返回结构化图

- GIVEN 某租户+数据源有可用的表说明、主键/外键内省或关系数据
- WHEN 召回执行
- THEN 响应携带与 `schema_hint` 表集合一致的结构化图
- AND 图包含表、列、主键/外键边,不包含凭证

#### Scenario: 图组装失败保持旧响应

- GIVEN 图组装因关系/元数据缺失或异常失败
- WHEN 召回执行
- THEN `schema_hint` 与既有响应字段照常返回
- AND 调用方按旧路径继续,不因缺少图被拒绝

#### Scenario: 角色歧义不写死

- GIVEN 某表同时具备事件与金额特征,无法唯一确定角色
- WHEN 图组装
- THEN 该表角色标记为未知或省略
- AND 不按表名或 Sakila 专属名称猜测角色

### Requirement: 外键图驱动桥接表补入

召回主结果确定后,系统 SHALL 按结构化图从已召回表出发补入问题所需的桥接表:
问题需要门店/员工等维度且事件表自带相应外键时,SHALL 优先沿事件表外键进入
维表;否则沿图中确定的最短外键路径补入。桥接表 SHALL 以尾部追加、去重、受
独立预算约束进入 `schema_hint`,并在 `relations_hint` 携带 JOIN 路径。无外键
路径 SHALL 零扩展,SHALL NOT 按表名或列名猜测关系。

#### Scenario: 事件到员工到门店桥接

- GIVEN 召回集含事件表,事件表外键指向员工表,员工表外键指向门店表
- WHEN 问句需要按门店统计事件
- THEN 员工表和门店表按外键路径补入
- AND schema_hint 尾部包含桥接表,relations_hint 包含两条 JOIN 路径

#### Scenario: 无路径不猜测

- GIVEN 图中没有从已召回表通往目标维度的外键路径
- WHEN 补入执行
- THEN 不补入任何表,不按名称/字符串相似度猜测关系

#### Scenario: 预算与主召回优先

- GIVEN 桥接路径数量超过图扩展预算
- WHEN 补入执行
- THEN 只补预算内路径,主召回表不被挤掉
- AND 超预算的扩展按与问题实体距离裁剪,结果可复现

#### Scenario: 图缺失零回归

- GIVEN 召回响应没有结构化图
- WHEN 桥接执行
- THEN 不新增扩展,既有关系召回与 schema_hint 行为保持不变

### Requirement: 召回剔除图里已没有的表

表说明向量路与全文路召回前 SHALL 读取该数据源的结构图;图完整时各路 SHALL
多取候选(名额的两倍),并剔除图管辖 schema 内已不是真实表的命中(已删除、改名
或分区子表的索引残留),再融合与截断。图管辖外的 schema 图无从判断,SHALL 保留。
图不可用、不完整或未注入读取端口时,名额与命中 SHALL 保持原样。SHALL NOT 自动
删除索引行。

#### Scenario: 分区子表残留不占名额

- GIVEN 索引里有支付表的按月分区子表行,而结构图里只有支付表
- WHEN 问句召回命中分区子表
- THEN 分区子表被剔除,后续真实表补入 top-K

#### Scenario: 管辖外 schema 的命中保留

- GIVEN 命中表的 schema 不在结构图管辖范围
- WHEN 召回
- THEN 该命中保留,提示词与图口径一致

#### Scenario: 图不可用时保持原样

- GIVEN 结构图采集失败或不完整
- WHEN 召回
- THEN 名额与命中与未引入该规则时相同

#### Scenario: 召回试跑同一口径

- GIVEN 管理面调用召回试跑
- WHEN 命中含索引残留
- THEN 试跑输出与生产召回一样剔除残留行

### Requirement: 交易金额问题的金额表补入

问句要求收入、实付一类交易金额且未声明按定价口径时,若已召回表中有事件表,
而图中存在指向该事件表、尚未进入 `schema_hint` 的金额角色表,系统 SHALL 把该
金额表以尾部追加方式补入 `schema_hint`,并在 `relations_hint` 携带它指向事件表
的 JOIN 路径。金额表已在清单、图不完整、没有已召回事件表、问句含定价口径或
补入数量超过上限时,SHALL NOT 继续补入;SHALL NOT 按表名或列名猜测金额表。

#### Scenario: 问收入补入金额表

- GIVEN 已召回租赁记录等事件表,支付表为金额角色且外键指向该事件表,但未进入清单
- WHEN 问句要求按门店统计租金收入
- THEN `schema_hint` 尾部出现支付表的结构行
- AND `relations_hint` 包含支付表指向租赁记录的 JOIN 路径

#### Scenario: 非交易金额问句不补

- GIVEN 同上
- WHEN 问句只统计租赁笔数,或写明按定价折算
- THEN 不补入金额表

#### Scenario: 金额表已在清单或无事件表不补

- GIVEN 支付表已在清单,或已召回表里没有事件表
- WHEN 问句要求统计收入
- THEN 不重复补入

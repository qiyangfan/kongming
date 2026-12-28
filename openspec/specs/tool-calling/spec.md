## Purpose

让 Agent 从「固定 NL2SQL 管线」升级为「可自主选择并调用工具的通用 AI Agent」:LLM 在运行时决定调哪个工具、接收结果、决定下一步(ReAct 循环);工具执行收口于控制面通用回调,经与 NL2SQL 同范式的六层纵深防御,AI 进程始终不持任何凭证(ADR-002)。

## Requirements

### Requirement: 工具定义与注册表

系统 SHALL 在控制面启动时自动注册一组内置工具，供 LLM 作为可调用函数消费。每个工具的元数据 MUST 包含唯一名称、自然语言描述、参数 JSON Schema、所需权限点、是否为写操作、幂等策略和是否需人工确认。控制面 SHALL 是工具注册与 schema 的唯一来源，并按调用方授权集注入工具 schema；Agent 面 SHALL NOT 维护独立工具清单。

注册表 SHALL 支持由各能力规范定义条件的可选工具。条件不满足时，该工具 MUST NOT 注册、注入或出现在工具清单中；工具注册表装配 SHALL 是相同配置得到相同结果的纯函数。Siku 专属工具不属于可选工具集合，按 `external-knowledge` 规范禁止。

#### Scenario: 启动后内置工具就绪

- GIVEN 控制面与 Agent 面均已启动
- WHEN 任意用户发起 ReAct 模式问答
- THEN 内置工具集合(至少含 validate_sql / execute_sql / rag_retrieve / create_system_announcement)经注入对 LLM 可见,LLM 可在其参数 schema 约束内选择调用

#### Scenario: 工具元数据可作为 LLM 函数签名消费

- GIVEN 一个已注册的工具
- WHEN Agent 面将注入的工具集合以 OpenAI 兼容的 function/tool schema 形式传给 LLM
- THEN LLM 产出的 tool_calls 中的工具名能在注入集中命中,参数结构符合该工具的 JSON Schema

#### Scenario: 未注册工具被拒绝

- GIVEN LLM 产出一个工具名不在注册表中的 tool_call
- WHEN Agent 面将该 tool_call 回调控制面执行
- THEN 控制面拒绝执行,返回明确的错误码,并落审计记录该次越权尝试

#### Scenario: Agent 面不维护独立工具 schema

- GIVEN 控制面新增或变更某工具的参数 schema
- WHEN 不改动 Agent 面任何代码或配置
- THEN 下一次 ReAct 调用即按新 schema 注入,Agent 面无漂移副本

#### Scenario: 部署级工具随配置出现

- GIVEN 部署满足某项可选工具对应能力规范规定的注册条件
- WHEN 控制面启动并处理 ReAct 调用
- THEN 该工具与常驻内置工具同范式出现在授权调用方的注入集中(权限过滤、审计、执行路径一致)

#### Scenario: 条件不满足时完全不存在

- GIVEN 某项可选工具的注册条件不满足
- WHEN 任意调用方发起 ReAct 问答
- THEN 该工具不出现在注入集与工具清单,未授权回调执行同样被拒并落审计——与「工具从未存在」不可区分

### Requirement: ReAct 工具调用循环(Agent 面)

Agent 面 SHALL 提供 ReAct 内核端点(内部令牌认证,ADR-002):LLM 根据用户意图自主决定调用哪个工具、接收工具结果、决定继续调工具还是产出最终答案。系统 MUST 保留既有 NL2SQL 链路 `/query` 与 `/query/stream`(8 节点图)的对外契约与行为不变,作为「预设工具配方」向后兼容。ReAct 端点终态响应 SHALL 与既有问答端点逐字段同构(success/verdict/summary/insights/stats/columns/rows/sql/retry_count/error,单一定义防漂移)。同一轮问答内的多次工具执行回调 SHALL 共用同一 trace_id。

#### Scenario: 数据查询场景 LLM 自主编排工具

- GIVEN 用户提问「查询租金最高的 5 部影片」,且 SQL 校验/执行/RAG 检索工具均已注入
- WHEN Agent 面进入 ReAct 循环
- THEN LLM 自主选择工具组合(如 rag_retrieve → 生成 SQL → validate_sql → execute_sql),最终返回的响应字段与既有 NL2SQL 链路逐字段同构

#### Scenario: 老链路向后兼容零回归

- GIVEN 评估集(016)中任一既有问题
- WHEN 经既有 `/query` 链路处理
- THEN 响应与行为与 019 之前完全一致,评估通过率不低于既有基线

#### Scenario: ReAct 链路评估等价

- GIVEN 评估集中任一数据查询问题
- WHEN 经 ReAct 内核处理
- THEN 响应字段语义与老链路等价,评估通过率不低于既有基线口径

#### Scenario: 循环终止条件

- GIVEN LLM 已收集足够信息
- WHEN LLM 在某一轮不再产出 tool_calls 而是产出最终文本答案
- THEN ReAct 循环终止,向控制面返回最终响应

### Requirement: ReAct 轮次上限与部分结果保留

ReAct 循环 SHALL 设轮次上限(可配置,缺省不超过 10),达到上限 SHALL 强制终止并返回结构化错误(携带已达上限提示),禁止无限循环。触顶终态 SHALL 携带已产出的部分结果——早前轮次若有成功 execute_sql,其结果集(columns/rows)与 SQL SHALL 随终态一并返回(error 与部分结果并存,消费方以 error 优先呈现、部分结果作参考),无已产出结果时仅返回错误。

#### Scenario: 循环深度上限保护

- GIVEN LLM 连续产出 tool_calls 未收敛
- WHEN 工具调用轮次达到配置上限
- THEN 循环强制终止并返回结构化错误(携带已达上限提示),无进一步工具副作用

#### Scenario: 轮次触顶保留部分结果

- GIVEN ReAct 循环第 2 轮 execute_sql 已成功返回结果集,后续轮次仍未收敛直至触顶
- WHEN 轮次上限触发强制终止
- THEN 终态 error 携带已达上限提示,且 columns/rows/sql 为该成功轮次的实际结果(不丢弃),消费方呈现错误与部分结果并存

### Requirement: ReAct 请求注入 Bot 系统提示

ReAct 请求 SHALL 纯增可选 bot_system_prompt(Bot 定义的系统提示,025):非空时替换内核默认系统提示的助手身份段(内核工具纪律后缀必须保留拼接),空时形态与注入前逐字一致。

#### Scenario: Bot 系统提示注入(025)

- GIVEN 请求携带 bot_system_prompt「你是售后客服助手」
- WHEN ReAct 内核组装系统提示
- THEN LLM 系统提示以 Bot 提示为身份与场景段,内核工具使用/效率/终止纪律后缀完整保留

#### Scenario: 无 Bot 提示零回归

- GIVEN 请求不携带 bot_system_prompt
- WHEN 内核执行
- THEN 系统提示与 025 之前逐字一致

### Requirement: 通用工具执行回调

系统 SHALL 提供通用内部端点 `POST /internal/tool/execute` 供 Agent 面回调控制面执行工具,MUST 复用既有内部端点的 X-Internal-Token 鉴权口径(ADR-002)。Agent 面 SHALL 只传递工具名、参数(标识符与文本)、调用方上下文(user_id/tenant_key/datasource_key)、trace_id 与幂等键(写工具),MUST NOT 持有或传递任何数据库凭证或外部系统凭证。响应 SHALL 为结构化三态:executed(含结果)/ rejected(防御层拒绝,含原因码)/ confirm_required(写工具待人工确认,含确认标识);传输层故障由 Agent 面收敛为工具执行错误观察喂回 LLM,不裸抛。

#### Scenario: 合法 token 工具执行

- GIVEN Agent 面携带正确的 X-Internal-Token 与一个合法 tool_call
- WHEN 回调控制面 /internal/tool/execute
- THEN 控制面经纵深防御后执行工具并返回结构化结果

#### Scenario: 非法或缺失 token 被拒绝

- GIVEN Agent 面携带错误或缺失的 X-Internal-Token
- WHEN 回调控制面 /internal/tool/execute
- THEN 控制面拒绝执行(403 口径同既有内部端点),不触发任何工具副作用

#### Scenario: AI 不持凭证的边界

- GIVEN 任一工具执行
- WHEN Agent 面将 tool_call 回调控制面
- THEN 所有凭证(数据库连接、外部 API key)仅由控制面持有与使用;Agent 面请求体中不含任何凭证字段

### Requirement: 工具纵深防御(六层)

每个工具的执行 MUST 经过六层独立防御,任一层被绕过仍有兜底:

1. **内部令牌与身份复校**:X-Internal-Token 校验 + 用户-租户绑定复校(与既有执行路由同构,fail-closed);工具执行请求 MUST 携带 user_id(无系统调用豁免——工具权限点校验需要真实主体)。
2. **工具权限点**:每个工具绑定权限点(如 tool:sql:execute、tool:announcement:create),调用方角色集不含该权限点即拒,最小授权。
3. **租户隔离**:跨租户执行 fail-closed 拒绝(沿用租户白名单复校),见「工具防御层:租户隔离与权限校验」。
4. **工具意图审核 + 参数 JSON Schema 校验**:意图审核先于参数校验,见「工具防御层:意图审核、参数校验与限流」。
5. **审计 + 限流**:每次工具执行(含拒绝)落 sys_tool_audit,超额限流拒绝,见同上 requirement。

#### Scenario: 工具权限点拒绝无权调用(接口层)

- GIVEN 一个角色未被授予某工具所需权限点(如未授 tool:announcement:create)
- WHEN 该角色触发的 tool_call 经控制面执行
- THEN 控制面拒绝执行并落审计(记录拒绝原因),不触发工具副作用

#### Scenario: 跨租户执行被拒(租户层)

- GIVEN 用户对目标 tenant_key 不在白名单
- WHEN tool_call 携带该 tenant_key 回调控制面
- THEN 控制面 fail-closed 拒绝,不执行工具,审计记录该次拒绝

#### Scenario: 写工具幂等防重复执行

- GIVEN 写工具(create_system_announcement)以相同幂等键被调用两次
- WHEN 第二次调用到达控制面
- THEN 控制面识别幂等键命中,不重复执行写动作,返回首次执行的结果

### Requirement: 工具防御层:租户隔离与权限校验

工具绑定权限点(如 tool:sql:execute、tool:announcement:create),调用方角色集不含该权限点即拒,最小授权;跨租户执行 SHALL fail-closed 拒绝(沿用租户白名单复校)。工具执行请求 MUST 携带 user_id(无系统调用豁免——工具权限点校验需要真实主体);X-Internal-Token 校验与用户-租户绑定复校与既有执行路由同构,fail-closed。

#### Scenario: 未绑定权限点的工具调用被拒

- GIVEN 调用方角色集不含某工具绑定权限点
- WHEN tool_call 回调控制面执行
- THEN 控制面在权限层即拒绝,不进入工具语义执行

### Requirement: 工具防御层:意图审核、参数校验与限流

意图审核 SHALL 先于参数 JSON Schema 校验:意图审核挂接 020(同 trace 写工具调用频次阈值,fail-closed),控制面按注册表 schema 校验 LLM 产出的 args,越界/畸形参数拒绝;该校验 SHALL 先于任何工具语义执行(写工具确认挂起点之后恢复执行时同一校验仍生效)。每次工具执行(含拒绝/失败/限流/待确认)SHALL 落 sys_tool_audit;SHALL 按租户+用户维度的固定窗口限流,超额拒绝并落审计。

#### Scenario: 意图审核先于参数校验(020)

- GIVEN 同一 trace 内写工具调用已达意图审核阈值,且本次调用参数畸形
- WHEN 该 tool_call 到达控制面
- THEN 意图审核先拒绝(GUARDRAIL_BLOCKED),参数校验不再执行;sys_guardrail_audit 与 sys_tool_audit 双落

#### Scenario: 参数 JSON Schema 越界拒绝

- GIVEN SQL 执行工具的参数 schema 规定 sql 字段必须是单条 SELECT 语句
- WHEN LLM 产出 args.sql 为一条 DROP 语句
- THEN 控制面参数校验层拒绝并落审计;该 DROP 不进入 SQL 执行通路

#### Scenario: 工具执行限流

- GIVEN 某用户的 tool_call 频率超过限流配额
- WHEN 超额请求到达控制面
- THEN 超额请求被拒绝(限流语义),审计记录该次限流

### Requirement: 内置工具集

系统 SHALL 内置以下工具,全部纳入注册表与纵深防御:

- **SQL 校验工具**(validate_sql,只读):调用既有 SQL 防火墙做 AST 预检。
- **SQL 执行工具**(execute_sql,只读):走既有执行路由全链路(防火墙 + data_scope 改写 + 只读池),SQL 通道恒只读不开写口子;携带 datasource_key 时沿用动态数据源绑定校验。
- **RAG 检索工具**(rag_retrieve,只读):走既有三路召回;召回零命中(schema 与历史双空)时 SHALL 回退实时内省(与老链路 retrieve 节点「RAG 优先、内省兜底」同语义),内省亦失败时返回空提示不误导。
- **系统公告创建工具**(create_system_announcement,写工具示例):落公告表 + 审计,require_confirm 默认人工确认,幂等键防重复发布。

#### Scenario: SQL 工具只读锁定不被写通道污染

- GIVEN execute_sql 工具已注册
- WHEN LLM 产出一个含 DDL/DML 的 SQL 经该工具
- THEN 该 SQL 仍被 SQL 防火墙拦截;写工具通道(公告)独立于 SQL 通路,不在 SQL 通路开口子

#### Scenario: 系统公告写工具端到端

- GIVEN 一个被授予 tool:announcement:create 的用户
- WHEN 用户说「发布一条系统公告:明日维护」,LLM 选 create_system_announcement 工具
- THEN 系统向前端下发确认请求(携带工具名、参数摘要、预期副作用);用户确认后,公告落库(含 title/content/publisher/创建时间),sys_tool_audit 落执行记录,幂等键防止重复发布

#### Scenario: SQL 执行工具保留数据源隔离

- GIVEN execute_sql 工具携带 datasource_key
- WHEN 执行动态数据源查询
- THEN 沿用动态数据源绑定校验 + 行级 data_scope 改写(与既有链路一致)

### Requirement: 写工具人工确认

标记 require_confirm 的写工具被调用时,系统 SHALL NOT 立即执行:控制面落待确认记录(status=PENDING_CONFIRM,含工具名/参数摘要/幂等键/过期时间),响应 confirm_required;Agent 面 SHALL 把「待确认」作为工具观察喂回 LLM,LLM 据此产出说明性最终答案(正常终态,不算失败)。问答响应 SHALL 纯增携带待确认调用信息(确认标识/工具名/参数摘要),供前端渲染确认卡片。用户确认 SHALL 经专用端点提交(归属校验:仅本会话发起人可操作),确认后控制面 SHALL 在执行外部写操作前持久记录执行已开始,再按幂等键执行同一工具并落执行回执消息;用户拒绝或确认过期 SHALL 落审计且不执行。同一确认标识的重复确认 SHALL NOT 重复写。执行已开始但结果未确认时,系统 SHALL 拒绝自动重放并提示先核实外部操作。

#### Scenario: 写工具挂起待确认

- GIVEN LLM 产出 require_confirm 写工具的 tool_call
- WHEN 控制面收到执行回调
- THEN 不执行写动作,落 PENDING_CONFIRM 审计,响应 confirm_required 携带确认标识
- AND 问答正常终态返回,响应含待确认调用信息

#### Scenario: 用户确认后执行

- GIVEN 存在本会话的待确认调用且未过期
- WHEN 会话发起人提交确认
- THEN 控制面执行该工具(六层防御全量再过一遍),落 EXECUTED 审计与执行回执消息

#### Scenario: 他人确认被拒

- GIVEN 待确认调用属于用户 A 的会话
- WHEN 用户 B 提交确认
- THEN 拒绝(归属校验),不执行,落审计

#### Scenario: 重复确认幂等

- GIVEN 用户已对某待确认调用确认并执行成功
- WHEN 同一确认标识再次提交确认
- THEN 返回首次执行结果,不产生重复写

#### Scenario: 恢复时不重放结果未知的写操作

- GIVEN 确认记录已持久标记为 EXECUTING,但进程在保存结果前退出
- WHEN chat 或任务恢复再次提交同一确认
- THEN 不再次执行写操作
- AND 返回结果未确认,提示先核实外部操作

### Requirement: 工具调用流式契约

ReAct 问答的公开流 SHALL 按 `query-streaming` 规格发送 `type=tool_call` 的过程事件。其 `data` SHALL 包含工具名 `tool_name` 和 `status`，状态取值为 `running`、`done` 或 `rejected`。`args_digest` 和 `result_digest` 为可选的截断摘要。一次工具调用 SHALL 报告开始与完成或被拒绝。工具完成或被拒绝后，问答流 SHALL 继续至问答自己的结尾事件。

#### Scenario: tool_call 事件下发

- GIVEN ReAct 开始一次工具调用
- WHEN 工具开始执行，随后执行完成或被防御层拒绝
- THEN API 发送 `tool_call` 事件，先报告 `running`，再报告 `done` 或 `rejected`
- AND 网页继续接收本轮问答，直到收到合法的 `result` 或 `error`

#### Scenario: 老前端向后兼容

- GIVEN 网页与 API 使用相同的事件格式，网页认识的事件类型少于 API
- WHEN 网页收到无法识别的事件类型，随后收到合法的 `result` 或 `error`
- THEN 网页跳过未知事件，照常处理问答结尾

### Requirement: 工具管理与审计查询

系统 SHALL 提供超管工具管理面:已注册工具清单查询(名称/描述/权限点/写属性/启用状态,只读)与工具执行审计分页查询(按工具/用户/租户/状态/时间筛选),管理端点要求权限点 system:tool:manage(仅 SUPER_ADMIN 种子覆盖)。审计查询 SHALL 沿用行级可见性口径:非 data_scope=ALL 的角色只能看自己的工具执行记录(与 014/015 同构)。

#### Scenario: 工具清单查询

- GIVEN SUPER_ADMIN 已登录
- WHEN 访问工具清单端点
- THEN 展示全部已注册工具的元数据(名称/描述/权限点/写属性/启用状态),只读

#### Scenario: 工具执行审计查询

- GIVEN SUPER_ADMIN 已登录
- WHEN 按工具名/状态/时间范围筛选审计
- THEN 返回 sys_tool_audit 分页结果

#### Scenario: 非超管无工具管理权限

- GIVEN 一个角色未被授予 system:tool:manage
- WHEN 访问工具管理端点
- THEN 返回 403(接口权限点拦截),落 perm_denied 审计

#### Scenario: 行级可见性

- GIVEN 非 ALL 数据范围的角色(被授予审计查询权的场景)
- WHEN 查询工具执行审计
- THEN 只返回本人记录,他人记录不可见

### Requirement: 代码执行工具

内置工具集 SHALL 纯增 run_python_code(cloud-code-sandbox spec 的行为
契约):参数 {code, data_sql?},权限点 tool:code:execute,非写工具
(沙箱无副作用出边界)免确认;注册表/handler 分发/审计/限流与既有
内置工具同构;工具 description SHALL 自带用法(df/pd/np/plt 可用,
data_sql 注入语义),不改动 Agent 面 prompt 资产。

#### Scenario: 注册表同构接入

- GIVEN 授权用户进入 ReAct 模式
- WHEN 工具 schema 注入
- THEN run_python_code 在列,description 含 df 注入用法;
  调用经六层防御与限流,handler 分发到沙箱执行

#### Scenario: 与既有工具零回归

- GIVEN 既有四工具(validate_sql/execute_sql/rag_retrieve/
  create_system_announcement)
- WHEN 本变更上线
- THEN 行为逐字段不变(注册表纯增,无既有键改动)

### Requirement: 动态工具解析(MCP 桥接)

execute_tool 主链 SHALL 在静态注册表未命中时查询动态工具解析端口
(mcp-interop spec 的注册面):命中动态工具的语义为 perm_code=
tool:mcp:use、写判定 fail-closed(无 readOnlyHint 即写工具)、
require_confirm 随写判定(走既有确认流);动态工具的 L4 参数校验
使用注册快照的 JSON Schema;未命中任一面 SHALL 维持
TOOL_NOT_REGISTERED 拒绝。工具清单端点 SHALL 合并展示静态内置
工具与当前租户 MCP 工具(MCP 工具带 server 溯源标记)。

#### Scenario: 动态工具进主链

- GIVEN 租户启用 server 注册了 mcp__fs__read_file(只读标注)
- WHEN 授权用户(tool:mcp:use)经 execute_tool 调用
- THEN 六层防御逐层生效,handler 分发至 MCP 出站调用

#### Scenario: 静态集零回归

- GIVEN 无 MCP server 配置的租户
- WHEN 执行工具调用与目录查询
- THEN 行为与 MCP 引入前逐字段一致(静态 REGISTRY 路径不变)

### Requirement: 多步 Todo 账本

ReAct 运行在多子目标场景 SHALL 维护本轮 Todo 账本:每条含目标、状态
(PENDING/DONE/FAILED/SKIPPED)、证据引用与失败/跳过原因。单目标简单问
SHALL 可不建账本,行为与引入前一致。账本状态迁移 SHALL 由工具执行结果
驱动:工具成功且产出结果方可置 DONE 并写证据;工具失败、校验拒绝、空
结果或能力不适用 SHALL 置 FAILED 或 SKIPPED 并填原因,SHALL NOT
置 DONE。语言模型自述不构成完成证据。

#### Scenario: 有证据才完成

- GIVEN 账本含「查华东销售额」且对应查询工具成功返回
- WHEN 工具结果回写
- THEN 该条置 DONE 且 evidence 指向本次工具调用
- AND 无工具成功的条目不得为 DONE

#### Scenario: 失败不得标完成

- GIVEN 某子目标工具返回能力不适用
- WHEN 回写账本
- THEN 该条为 FAILED 或 SKIPPED 并带原因
- AND 不出现在已完成集合

### Requirement: 预算退出诚实

运行因步数、Token 或超时预算耗尽而停止时,未完成账目 SHALL 保持
PENDING/FAILED/SKIPPED 原状,SHALL NOT 被改写为 DONE。收口 SHALL 以
部分完成语义披露剩余目标。

#### Scenario: 预算耗尽不谎称完成

- GIVEN 三条目标完成两条后触发预算退出
- WHEN 生成收口文本
- THEN 第三条保持未完成
- AND 文本不得声称全部完成,并披露未完成目标

### Requirement: 收口与账本一致

存在非 DONE 账目时,收口文本 SHALL 逐项如实说明未完成或失败原因,
SHALL NOT 使用「已全部完成/所有问题均已回答」等全称完成措辞。全部
DONE 时收口正常交付各目标结论。无账本(单目标)时收口行为与引入前
逐字一致。

#### Scenario: 未完成清单披露

- GIVEN 账本一 DONE、一 FAILED
- WHEN 生成收口
- THEN DONE 项给出结论,FAILED 项说明未完成原因
- AND 文本不含全称完成断言

#### Scenario: 全部完成正常收口

- GIVEN 账本全部 DONE
- WHEN 生成收口
- THEN 正常综合各结论,不强制附失败清单

#### Scenario: 无账本零回归

- GIVEN 单目标问答且未建账本
- WHEN 生成收口
- THEN 行为与引入前逐字一致

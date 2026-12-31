# Design

## Context

澄清轮链路现状(已核实):
- 产生:①`route_intent`(意图路由 LLM,`INTENT_ROUTE_SYSTEM` 一帧产出 JSON
  `{intent, ambiguous, clarify_question, confidence, reason, subqueries}`,
  `parse_intent_route` 解析与收口均 fail-open);②`generate` 前置的时间口径
  确定性澄清(`sqltimebasis.time_basis_clarification`,反问句由两个口径候选
  文本拼装)。两者早退形态一致:`{end_reason:"no_data", error:<反问>,
  fallback_type:FALLBACK_CLARIFY}`。
- 直通:`QueryOut`(agent /query 响应)→ api `agent_client` 解析为 `AgentReply`
  → `_assemble_outcome` 装配 `ChatOutcome`(fallback_type 直通先例)→
  `ChatQueryOut`(字段注释已定义 CLARIFY 轮语义)。
- web:全流式消费,finalize 事件携完整 `ChatQueryOut`,`toSyntheticMessage`
  组装快照 assistant 消息;澄清轮现无任何特判,反问按普通文本渲染。

## Goals / Non-Goals

**Goals:**
- 两处澄清源产出结构化选项,契约三层直通,web 渲染可点按钮、点击即答
- 全链路纯增字段,零新增模型调用、零 schema 变更、零服务端新状态

**Non-Goals:**
见 proposal Non-goals(判定口径/防循环不动、选项不落库、无评测题集、无编辑形态)。

## Decisions

### D1 选项产出:两源各自产出,同帧扩展

- 时间口径澄清:`time_basis_clarification` 返回值从 `str | None` 改为携带
  选项的复合形态(反问文本 + 两选项),选项文本复用 `option_label`/时间列
  标签拼装(与反问句内候选逐字同源——单一事实源,不另造文案)。
- 意图路由:`INTENT_ROUTE_SYSTEM` JSON 增 `clarify_options` 字段(2–4 条、
  每条一句可执行问句);`parse_intent_route` 同帧解析,收口规则对齐既有
  fail-open 风格(非数组/空串/超长滤除,超量截断)。提示词示例给出候选形态,
  并约束「候选=用户可原样点击发送的完整问句」。
- 早退载荷:两处早退 state 增加 `clarify_options` 字段(非澄清路径不写,
  dict 缺键即空)。

### D2 契约直通:镜像 fallback_type 路径

- `QueryOut.clarify_options: list[str] = []`;`_build_query_out` 从
  `diagnostics(final)` 同款路径带出。
- api:`AgentReply.clarify_options` → `ChatOutcome.clarify_options` →
  `ChatQueryOut.clarify_options`;装配点仅在 `fallback_type=CLARIFY` 分支
  透传非空值,其余轮恒空(服务端收敛,不信任上游乱填)。
- 流式:终态 result 帧即 QueryOut/ChatQueryOut 序列化,同构自动成立;
  不新增帧类型。

### D3 落库口径:不落库

- `result_json` 与 `chat_message` 不携带选项;历史回显结构
  (`SessionMessage`/`MessageResult`)不加字段。理由:选项是当轮反问的瞬时
  affordance,已答轮再渲染按钮是噪音;问句文本已持久化,手打回答不受影响。
- 备选(随 result_json 落库+历史回显)被否:存储/回显链路改动面大,收益仅
  「刷新后仍有按钮」,而刷新后反问轮通常已被回答。

### D4 web 渲染与点击语义

- `toSyntheticMessage` 把 `out.clarify_options` 挂到合成消息(快照本地态,
  历史消息天然无此字段);消息行在澄清轮且有选项时渲染按钮组(样式走既有
  聊天 affordance 标准件,禁手搓),点击调既有发送函数、以选项文本为
  question 提交。
- 按钮渲染条件:`fallback_type==="CLARIFY" && options.length>0`;合成消息
  需携带 fallback_type(现 `SessionMessageOut` 无该字段——web 侧以本地扩展
  形态挂 options 与标记,不动生成类型的历史回显面)。

### D5 兼容与钳制

- 字段全链路纯增缺省空:旧 agent(无字段)/旧 api(不透传)→ web 空数组
  不渲染;旧 web 忽略新字段。
- 钳制:选项数 ≤4、单条 ≤120 字符(agent 侧收口,api 侧不重复校验——信任
  边界内直通,语义有效性由「点击即普通问句」保证,畸形文本最坏等同用户
  手打)。

## Risks / Trade-offs

- 路由 LLM 的候选质量波动:候选是提示词引导的模型产物,可能给出不可执行
  的候选——点击后走既有链路(NO_RELEVANT_TABLE 兜底/再澄清被防循环门抑制),
  最坏等同一次手打差问句;不做服务端候选校验(避免预设租户语义,铁律 8)。
- 流式与同步双通道一致性:同构由「同一 ChatQueryOut 序列化」保证,契约
  测试钉两通道同构(FAILED/error_detail 先例同款钉法)。
- 选项文本与反问文本重复感:时间口径澄清的反问句已含两候选表述,按钮与
  文本并存是刻意冗余(文本保底、按钮提速);若真实使用反馈嫌啰嗦,后续可
  让反问句在携带选项时收敛为引导语(另行小变更,不在本批)。

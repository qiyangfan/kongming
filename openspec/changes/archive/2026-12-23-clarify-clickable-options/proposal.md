# Proposal

## Why

孔明的澄清反问(兜底轮 `fallback_type=CLARIFY`)当前只产出一句自由文本反问,用户
只能手打回答。歧义问句的常见歧义维度(时间口径/主体归属)天然存在少量离散候选
——时间口径确定性澄清的问句文本本就是由「事件时间口径/金额时间口径」两个候选拼装
而成,结构化候选是顺路产出而非新增能力。把候选以纯增字段 `clarify_options` 送达
前端渲染为可点选项、点击即把选项文本作为下一轮问句,可以把「反问→补全→重答」的
一轮交互从两次手打降为一次点击;服务端「问句点名路径」的放行逻辑与防循环硬门
均已就绪,点击发送的就是普通问句,后端零新增状态(2026-12-23 owner 下达落地指令,
此前已裁定方案,见 HANDOFF 开放决策项)。

调研结论(链路事实):
- 澄清产生仅两处,均早退 `{end_reason:"no_data", error:<反问>, fallback_type:CLARIFY}`:
  ①意图路由 LLM(`route_intent`,ambiguous=true,提示词一帧产出,判据/抑制/防循环
  均为确定性规则);②时间口径确定性澄清(`sqltimebasis.time_basis_clarification`,
  事件/金额时间两可时,选项文本已参与问句拼装)。
- 契约直通路径现成:`QueryOut`(agent)→ `AgentReply`(api 解析)→ `ChatOutcome`
  → `ChatQueryOut`;`fallback_type` 已按「纯增进响应与流式终态、历史回显不携带」
  的先例贯通(chat spec「兜底轮持久化与呈现」),选项字段走同一条路径。
- Web 全流式,finalize 事件携完整 `ChatQueryOut`(`toSyntheticMessage` 组装快照
  消息);前端当前对澄清轮零特判(纯文本渲染),按钮是纯新增渲染分支。

## What Changes

- agent 面:两处澄清源产出结构化候选选项——时间口径澄清直接产出两选项(事件/
  金额口径,文本自足可点击执行);意图路由提示词在既有 JSON 输出上扩展
  `clarify_options` 数组(同一次调用,零新增模型调用),产 2–4 条自足候选;选项
  缺失/畸形 fail-open(反问文本照常,无按钮);防循环轮不带选项;`QueryOut` 纯增
  `clarify_options`。
- api 面:`AgentReply` / `ChatOutcome` / `ChatQueryOut` 纯增 `clarify_options`
  直通(仅 `fallback_type=CLARIFY` 轮语义有效,其余轮恒空);流式终态帧与同步响应
  同构;**选项不落库**(与 fallback_type「历史回显不携带」先例同构,瞬时 affordance)。
- web 面:终态快照把选项挂到 assistant 合成消息;`fallback_type=CLARIFY` 且选项
  非空时渲染可点选项按钮,点击即以选项文本作为下一轮问句走既有发送通道(既有
  防循环与点名放行逻辑自然接管);历史消息与非澄清轮不渲染;旧版 agent 无字段
  时不渲染(纯文本照旧)。
- 契约管线:OpenAPI 纯增字段,`make contracts` 同步产物(ADR-005)。

## Capabilities

### New Capabilities

(无新能力域;澄清行为与响应契约的既有归属域内新增要求。)

### Modified Capabilities

- `nl2sql-agent`:新增「澄清反问结构化候选选项」要求(两处澄清源的选项产出、
  同帧扩展零新增调用、fail-open、防循环轮不带选项)。
- `chat`:新增「澄清轮可点选项」要求(响应纯增字段、历史不携带、web 渲染与
  点击语义、旧版零回归)。

## Impact

- `apps/agent/kongming_agent/`(intent_nodes 提示词与解析、sqltimebasis、main.py
  QueryOut)、`apps/api/kongming/chat/`(agent_client/finalize/results/schemas)、
  `apps/web/src/pages/chat/`(快照消息组装、消息行渲染、composer 发送)、
  `contracts/openapi.json`。
- 无 schema 变更(选项不落库);无信任边界变化(agent 零凭证不动,ADR-002);
  契约纯增(ADR-005)。

## Non-goals

- 不改澄清判定口径、抑制规则与防循环硬门(全部确定性规则原样);不引入独立
  澄清会话状态(nl2sql-agent spec 明令禁止)。
- 选项不落库、不入历史回显:刷新丢失按钮但问句文本仍在,用户仍可手打回答;
  不为历史回显补选项存储。
- 不新增澄清选项评测题集:现有兜底澄清评测口径不动,选项为纯增 affordance。
- 不做按钮的编辑/多选形态:点击即原样发送,用户仍可自由手打;不做选项的
  服务端校验绑定(选项文本就是普通问句)。
- 不给闲聊轮(CHITCHAT)产出选项。

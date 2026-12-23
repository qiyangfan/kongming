# Tasks

## 1. agent 面选项产出(测试先行)

- [ ] 1.1 失败测试:时间口径澄清返回复合形态(反问文本+两选项,选项与反问句候选同源)、路由解析收口(`clarify_options` 2–4 条截断/空串超长滤除/非数组 fail-open)、两处早退 state 携带选项、防循环轮不写选项
- [ ] 1.2 实现:`INTENT_ROUTE_SYSTEM` 增 `clarify_options` 字段与示例约束、`parse_intent_route` 扩展、`time_basis_clarification` 复合返回、两处早退载荷、`QueryOut.clarify_options` 纯增;agent 门禁相关套件绿

## 2. api 面契约直通(测试先行)

- [ ] 2.1 失败测试:`AgentReply`/`ChatOutcome`/`ChatQueryOut` 直通、仅 CLARIFY 轮透传非空(其余轮恒空,上游乱填收敛)、流式终态帧与同步响应同构、result_json/历史回显不含选项
- [ ] 2.2 实现:agent_client 解析、finalize 装配点透传(装配点收敛非 CLARIFY 恒空)、schemas 纯增;套件绿

## 3. 契约导出

- [ ] 3.1 `make contracts` 零漂移提交(ChatQueryOut 纯增字段进 OpenAPI;web/admin 类型重生成)

## 4. web 面渲染与点击(测试先行)

- [ ] 4.1 失败测试:合成消息携带选项与澄清标记(快照本地态)、`fallback_type=CLARIFY` 且选项非空渲染按钮组、点击以选项文本经既有发送通道提交、历史消息与非澄清轮不渲染、旧 agent 空字段纯文本照旧
- [ ] 4.2 实现:`toSyntheticMessage` 挂选项、消息行按钮组(既有 affordance 标准件)、点击接线;`pnpm typecheck && pnpm lint` + 宪法自检 grep 绿;375/768/1280 三档 + 亮暗两态走查

## 5. 收口

- [ ] 5.1 spec deltas(nl2sql-agent/chat)`openspec validate --strict` 绿;全量 `--all --strict` 不回落;HANDOFF 现值更新(反问可点选项落地,开放决策项销账)
- [ ] 5.2 api/agent/web 门禁子集绿;评审循环(ai-code-review)完成
- [ ] 5.3 后续项登记:反问句在携带选项时收敛为引导语(反馈驱动另议);选项质量经真实使用观察

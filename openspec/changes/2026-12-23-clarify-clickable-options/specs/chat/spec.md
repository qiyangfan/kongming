# chat spec delta(2026-12-23-clarify-clickable-options)

## ADDED Requirements

### Requirement: 澄清轮可点选项

问答响应 SHALL 纯增携带 `clarify_options`(字符串数组,缺省空):仅
`fallback_type=CLARIFY` 轮语义有效(承载 agent 产出的自足候选选项文本),
其余轮次 SHALL 恒为空;流式终态帧与同步响应 SHALL 同构携带。选项 SHALL NOT
落库、SHALL NOT 进入历史回显(与 `fallback_type` 先例同构:瞬时 affordance,
刷新丢失按钮而反问文本仍在)。web SHALL 在终态快照满足「澄清轮且选项非空」
时把选项渲染为可点按钮,点击 SHALL 以该选项文本作为下一轮问句经既有发送
通道提交(服务端防循环与「问句点名路径」放行逻辑自然接管,SHALL NOT 引入
独立澄清状态或选项回执语义);历史消息与非澄清轮 SHALL NOT 渲染按钮;选项
为空或旧版 Agent 未携带该字段 SHALL NOT 渲染按钮(纯文本反问呈现照旧)。

#### Scenario: 澄清轮响应携带选项

- GIVEN 澄清轮早退且 agent 产出非空选项
- WHEN 同步响应与流式终态帧返回
- THEN `clarify_options` 携带选项文本数组,与 `fallback_type=CLARIFY` 同现
- AND 两条通道字段同构

#### Scenario: 非澄清轮与历史恒空

- GIVEN 正常取数轮、闲聊轮与任一历史消息
- WHEN 响应或历史回显组装
- THEN `clarify_options` 为空数组,web 不渲染按钮

#### Scenario: 快照渲染按钮且点击即答

- GIVEN 终态快照为澄清轮且选项非空
- WHEN web 渲染该 assistant 消息
- THEN 选项以可点按钮呈现于反问文本旁
- AND 点击任一选项,以选项文本作为下一轮问句经既有发送通道提交,服务端照常
  处理(无选项回执语义)

#### Scenario: 旧版 Agent 零回归

- GIVEN agent 未返回 clarify_options 字段(旧版)
- WHEN 澄清轮响应组装与 web 渲染
- THEN 选项为空,反问以纯文本呈现,交互与引入前一致

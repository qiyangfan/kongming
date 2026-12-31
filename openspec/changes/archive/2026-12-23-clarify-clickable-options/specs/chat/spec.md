# chat spec delta(2026-12-23-clarify-clickable-options)

## ADDED Requirements

### Requirement: 澄清轮可点选项

问答响应 SHALL 携带缺省为空的 `clarify_options` 字符串数组;仅
`fallback_type=CLARIFY` 时可非空,同步响应与流式终态 SHALL 同构。选项 SHALL
最多 4 条且每条不超过 240 字;控制字符与连续空白 SHALL 规整为单个空格并裁剪
首尾空白。选项 SHALL NOT 落库或进入历史回显。web SHALL 仅为当前页面内选项非空的澄清轮显示按钮;
点击后以选项文本经既有通道提交下一轮问句。普通轮、历史消息、空选项及旧版
Agent 响应 SHALL 不显示按钮,反问文本照常呈现。消息回查替换终态快照后,web
SHALL 按消息 ID 在内存保留选项至会话切换或重新载入;SHALL NOT 保存到服务端。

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

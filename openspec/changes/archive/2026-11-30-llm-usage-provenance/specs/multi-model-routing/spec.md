## ADDED Requirements

### Requirement: LLM 用量出口归因

模型注册表条目 SHALL 支持可选 `via` 字段，取值 `muniu|direct|unknown`（缺省 unknown）；
单模型配置 SHALL 支持 `KM_AGENT_LLM_VIA` 声明缺省出口；`via` SHALL 只写入用量记录，
SHALL NOT 参与任务路由、出站协议、供应商白名单或上下文窗口判定；畸形值 SHALL 按
unknown 处理并告警，不拒配整条目；unknown SHALL NOT 触发控制面上报。

#### Scenario: 直连条目归因

- GIVEN 注册表条目 base_url 指向官方端点且 via=direct
- WHEN 该条目完成一次调用
- THEN 用量记录 via=direct，路由/协议/白名单行为不变

#### Scenario: 网关条目归因

- GIVEN 条目 base_url 指向 muniu 且 via=muniu
- WHEN 该条目完成一次调用
- THEN 用量记录 via=muniu，控制面不生成 LLM 事件

#### Scenario: 缺省未知

- GIVEN 条目未声明 via 且单模型未配置 KM_AGENT_LLM_VIA
- WHEN 完成调用
- THEN 用量记录 via=unknown，不触发控制面上报，不拒配
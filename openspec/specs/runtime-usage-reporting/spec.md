# runtime-usage-reporting Specification

## Purpose

孔明的运行时用量与健康上报：把产品事件与健康事件可靠推送到锦官，带服务认证、缓冲、重试与幂等；LLM 计费行由 muniu 上报，kongming 只报产品事件，并在显式开启时为直连（via=direct）的 LLM 调用上报非计费观测事件。

## Requirements

### Requirement: 用量事件上报

kongming SHALL 上报租户/用户/Bot 维度的产品事件（会话/工具/工作流/任务/报告）；事件
SHALL 含来源、维度、幂等键与时间；控制面不可用 SHALL 本地缓冲并重试；SHALL 只对
`via=direct` 且 `status=SUCCESS` 的 token 计量 LLM 调用上报非计费 token 事件
（kind=LLM、model/tokens），SHALL NOT 上报 LLM 费用/成本字段；经 muniu 路由的 LLM
调用 SHALL NOT 上报（由 muniu 报计费行）；失败/0-token 调用 SHALL NOT 进入事件
（只保留本地观测）；SHALL NOT 上报提示词/结果内容或凭据；上报 SHALL 认证服务身份。
API 进程内直连的实体抽取（`doc_entity`）SHALL 按 `KM_DOC_ENTITY_LLM_VIA` 归因并
同口径上报；无 token 计量的辅助出站（如精排）SHALL NOT 进入事件范围。

#### Scenario: 正常上报

- WHEN 问答完成
- THEN 产品事件发送，控制面聚合

#### Scenario: 不重复上报 LLM

- WHEN LLM 调用经 muniu 路由
- THEN 只由 muniu 报计费行，kongming 不报该调用的 LLM 事件

#### Scenario: 断网缓冲

- GIVEN 控制面不可用
- WHEN 产生产品或直连 LLM 事件
- THEN 本地缓冲，恢复后补发

#### Scenario: 匿名拒绝

- WHEN 无服务身份上报
- THEN 401/403，不落库

### Requirement: 健康上报

kongming SHALL 周期上报健康/版本/能力；控制面 SHALL 更新服务注册表；健康上报失败 SHALL NOT 影响本地服务；上报 SHALL 幂等。

#### Scenario: 健康心跳

- WHEN 周期到达
- THEN 控制面 last_seen 更新

#### Scenario: 上报失败

- GIVEN 控制面不可用
- WHEN 心跳失败
- THEN 本地继续服务，不崩溃

### Requirement: 直连 LLM 用量事件

kongming SHALL 仅在 `control.llm_usage_report` 开启、调用出口为 `via=direct` 且
`status=SUCCESS` 时，为本地 LLM 用量生成非计费事件；事件 SHALL 含
`eventId=record_id`、`kind=LLM`、`metric=llm.tokens`、`quantity=total_tokens`、
`unit=tokens`、`model`、`tenantKey`（有租户上下文时）、`occurredAt`；SHALL NOT 含提示词/结果/费用/
凭据；缺省关闭，`via=muniu|unknown` 与失败/0-token 调用 SHALL NOT 生成；事件
SHALL 经现有 outbox 补发并按 eventId 幂等。API 进程内直连的实体抽取
（`doc_entity`）SHALL 按 `KM_DOC_ENTITY_LLM_VIA` 归因并同口径上报；无 token 计量
的辅助出站（如精排）SHALL NOT 进入事件范围。

#### Scenario: 直连开启

- GIVEN 调用经官方端点且开关开启
- WHEN 本地用量落库
- THEN 一条非计费 LLM 事件入 outbox，重投不重复

#### Scenario: 默认关闭

- GIVEN 开关缺省
- WHEN 任意 LLM 调用完成
- THEN 不生成控制 LLM 事件，行为与变更前一致

#### Scenario: 网关不重复

- GIVEN 调用经 muniu 路由
- WHEN 用量落库
- THEN 不生成控制 LLM 事件，计费由 muniu usage 行承担

#### Scenario: 失败调用不上报

- GIVEN 直连调用失败（status=ERROR，token=0）
- WHEN 本地用量落库
- THEN 保留本地观测（calls_error），不生成控制 LLM 事件

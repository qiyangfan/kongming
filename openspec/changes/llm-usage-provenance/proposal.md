# Proposal: llm-usage-provenance（kongming 直连 LLM 用量归因）

## Why

kongming ADR-007（2026-09-26 修订）已把官方直连定为一等公民，muniu 只是可选端点；
但 `runtime-usage-reporting` 和 `control/usage.py` 仍假设所有 LLM 调用都经 muniu，
禁止把 LLM token 放进控制事件，LLM 用量只落本地 `sys_llm_usage`。直连部署下，锦官
完全看不见这部分 LLM 用量。锦官同名 change 已把接收面拆成“计费行只 muniu；直连 LLM
非计费事件可观测”，本 change 补齐生产方：只在直连路由上报非计费 LLM 事件，经 muniu
的调用继续由 muniu 报计费行。

## What Changes

- 模型注册表/单模型配置增加 `via=muniu|direct`（缺省 unknown），不参与路由/协议判定；
  agent 把实际出口写入用量记录。
- agent → API 的 `UsageRecordIn` 增加稳定 `record_id` 与 `via`；本地 `sys_llm_usage`
  增加 `via`，`record_id` 作为本地记录 ID。
- API 的控制用量 outbox 增加 LLM 事件：仅当 `control.llm_usage_report=true` 且
  `via=direct` 时，按本地用量生成 `kind=LLM`、`metric=llm.tokens`、`unit=tokens`、
  `model/total_tokens/tenant/occurredAt` 的非计费事件；`eventId=record_id` 幂等；
  不带 prompt/result/cost/凭据。
- 默认关闭（零回归）；经 muniu 的调用不产生控制 LLM 事件；本地观测不变。
- 对应 jinguan 同名 change 的接收面；muniu 同名 change 只修正计费来源表述。

## Non-goals

- 不做 LLM 计费/费用/定价/钱包扣款；不上报 cost 字段。
- 不上报提示词、结果、凭据；不改变本地 LLM 用量采集/展示。
- 不改变任务路由、模型选择、协议出站、供应商白名单。
- 不新增控制端点；不把 LLM 用量塞进产品事件的无类型 attributes。

## Capabilities

### Modified Capabilities

- `runtime-usage-reporting`：直连 LLM 非计费事件上报；产品事件口径保持。

### Added Capabilities

- `multi-model-routing`：用量出口归因 `via`（muniu/direct/unknown），不改变路由。

## Impact

agent/API 配置、`UsageRecordIn`/`sys_llm_usage` 迁移、控制 outbox/事件映射、测试与文档；
锦官接收面已由同名 change 定义；muniu 无需代码变更。默认关闭，上线顺序为锦官接收面先行。

## 待决策（实施前闸门）

- 直连 LLM 用量是否要求计费？若要求，另立定价/成本归属 change；本 change 只做非计费观测。
- `via` 的缺省：unknown（不上报）优先于 direct，避免存量 via-muniu 部署误开双计。
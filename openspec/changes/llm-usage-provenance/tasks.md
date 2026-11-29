# Tasks

## 0. 实施前闸门

- [ ] 0.1 确认直连 LLM 用量在锦官侧只做非计费观测；若要计费，另立定价/成本归属 change，本 change 暂停。
- [ ] 0.2 与 jinguan 同名 change 对齐接收面（model/kind=LLM/非计费）与上线顺序；muniu 同名 change 只改口径。

## 1. 出口归因

- [ ] 1.1 `multi-model-routing`：注册表条目可选 `via=muniu|direct|unknown`（缺省 unknown）；单模型 `KM_AGENT_LLM_VIA`；不参与路由/协议/白名单/窗口判定；畸形值按 unknown + 告警。
- [ ] 1.2 agent `LlmClient` 解析每次调用实际出口，写入用量记录 `via`；`UsageRecordIn` 增加稳定 `record_id` 与 `via`。
- [ ] 1.3 `sys_llm_usage` 追加 `via`（默认 unknown），行 ID 用 `record_id`；迁移只增不改；旧 agent/旧行 unknown 不转发。
- [ ] 1.4 测试：注册表 via 校验/默认；mixed 路由（direct/muniu）各自标注；路由/协议/白名单零变化。

## 2. 控制事件

- [ ] 2.1 配置 `control.llm_usage_report=false` 缺省；为 true 且 `via=direct` 时生成非计费 LLM 事件；`via=muniu|unknown` 不生成。
- [ ] 2.2 `ProductEvent`/outbox payload 增加可选 `kind/quantity/unit/model`（默认 PRODUCT/1/event/null）；`send_usage` 映射 jinguan `usage-events`；旧 payload 兼容。
- [ ] 2.3 事件字段：`eventId=record_id`、`metric=llm.tokens`、`quantity=total_tokens`、`unit=tokens`、`model`、`tenantKey`、`occurredAt`；无 prompt/result/cost/credential。
- [ ] 2.4 上报异步：`/internal/llm-usage` 落库后入队/outbox，不阻断问答；控制面不可用按既有退避/补发。
- [ ] 2.5 测试：默认关闭零事件；direct 开启一条/幂等重投；muniu 路由零事件；outbox 旧 payload；控制面失败不阻断；source/model 与 jinguan schema 对拍。

## 3. 文档与验收

- [ ] 3.1 更新 `runtime-usage-reporting`/`multi-model-routing` spec；README/runbook/compose 给出直连（direct）与 muniu（muniu）两种配置与默认关闭说明。
- [ ] 3.2 归档后手改 `runtime-usage-reporting` Purpose（不再写“只报产品事件”）；三仓归档前互引/`--specs --strict`。
- [ ] 3.3 `make check`（或本仓等价门禁）全绿；真实 Keycloak 身份直连事件对 jinguan 冒烟；muniu 计费行不重复。
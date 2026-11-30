# Tasks

## 0. 实施前闸门

- [x] 0.1 确认直连 LLM 用量在锦官侧只做非计费观测；若要计费，另立定价/成本归属 change，本 change 暂停。
      2026-11-30 复核：jinguan 同名 change 已归档，事件只聚合不写 usage_records/ledger；本 change 不涉及费用字段。
- [x] 0.2 与 jinguan 同名 change 对齐接收面（model/kind=LLM/非计费）与上线顺序；muniu 同名 change 只改口径。
      2026-11-30：接收面（jinguan）先上；muniu 口径已改完；本仓生产方默认关闭，显式开启才上报。

## 1. 出口归因

- [x] 1.1 `multi-model-routing`：注册表条目可选 `via=muniu|direct|unknown`（缺省 unknown）；单模型 `KM_AGENT_LLM_VIA`；不参与路由/协议/白名单/窗口判定；畸形值按 unknown + 告警。
      2026-11-30：ModelEntry.via + normalize_via；畸形告警不拒配；注册表/路由/白名单测试零变化。
- [x] 1.2 agent `LlmClient` 解析每次调用实际出口，写入用量记录 `via`；`UsageRecordIn` 增加稳定 `record_id` 与 `via`。
      2026-11-30：四元组目标 (client, model, protocol, via) 随尝试逐条记录；UUIDv7 record_id；混合路由测试 direct/muniu 各自标注。
- [x] 1.3 `sys_llm_usage` 追加 `via`（默认 unknown），行 ID 用 `record_id`；迁移只增不改；旧 agent/旧行 unknown 不转发。
      2026-11-30：迁移 0078 只增列（CHECK 三值）；/internal/llm-usage 以 record_id 幂等落库；旧 agent 兼容测试。
- [x] 1.4 测试：注册表 via 校验/默认；mixed 路由（direct/muniu）各自标注；路由/协议/白名单零变化。
      2026-11-30：test_model_routing/test_usage_collector/test_llm_protocol/test_outbound_resilience 全绿。

## 2. 控制事件

- [x] 2.1 配置 `control.llm_usage_report=false` 缺省；为 true 且 `via=direct` 时生成非计费 LLM 事件；`via=muniu|unknown` 不生成。
      2026-11-30：Settings.control_llm_usage_report + .env 注释；默认关闭/开启两态测试。
      2026-11-30 评审补漏：bot 同步落库路径（UsageSinkAdapter）与 agent 上报共用同一入队口径（llmusage/events.py）。
      2026-11-30 二次收口：事件只报成功且 token 计量的调用；API 进程内实体抽取补 usage token 采集
      与 KM_DOC_ENTITY_LLM_VIA 归因并接入同一口径；精排无 token 计量明确排除。
- [x] 2.2 `ProductEvent`/outbox payload 增加可选 `kind/quantity/unit/model`（默认 PRODUCT/1/event/null）；`send_usage` 映射 jinguan `usage-events`；旧 payload 兼容。
      2026-11-30：outbox 往返+旧 payload 缺省回放测试；send_usage 输出与 jinguan schema v1 字段对拍。
- [x] 2.3 事件字段：`eventId=record_id`、`metric=llm.tokens`、`quantity=total_tokens`、`unit=tokens`、`model`、`tenantKey`、`occurredAt`；无 prompt/result/cost/credential。
      2026-11-30：build_llm_usage_event 固定字段；attributes 恒空；测试断言字段集。
- [x] 2.4 上报异步：`/internal/llm-usage` 落库后入队/outbox，不阻断问答；控制面不可用按既有退避/补发。
      2026-11-30：落库后非阻塞 enqueue；复用既有 outbox 1 分钟退避/补发；失败不影响响应。
- [x] 2.5 测试：默认关闭零事件；direct 开启一条/幂等重投；muniu 路由零事件；outbox 旧 payload；控制面失败不阻断；source/model 与 jinguan schema 对拍。
      2026-11-30：test_llm_usage 新增 6 例（含重投 accepted=0、事件不重复、旧 agent unknown、非法 via 422）；test_control 新增 outbox/schema 2 例；
      评审补漏另增 bot 同步路径 1 例（direct 生成/重投幂等/muniu 零事件）。

## 3. 文档与验收

- [x] 3.1 更新 `runtime-usage-reporting`/`multi-model-routing` spec；README/runbook/compose 给出直连（direct）与 muniu（muniu）两种配置与默认关闭说明。
      2026-11-30：spec delta 已备；README/docs/model-providers/.env.example/docker-compose 增 via 与 llm_usage_report 说明（默认关闭）。
- [x] 3.2 归档后手改 `runtime-usage-reporting` Purpose（不再写“只报产品事件”）；三仓归档前互引/`--specs --strict`。
      2026-11-30：本 change 已归档；spec Purpose 已改；三仓 strict 复查通过（见验收记录）。
- [x] 3.3 `make check`（或本仓等价门禁）全绿；真实 Keycloak 身份直连事件对 jinguan 冒烟；muniu 计费行不重复。
      2026-11-30：agent-check/api-check 全绿；真实 Keycloak `kongming-control`（control:usage）对隔离 jinguan(19090) 冒烟 200：
      重投幂等 1 行、source=kongming/kind=LLM/qty=42/model=qwen-plus、usage_records=0、ledger_entries=0；muniu 未参与，无计费重复。
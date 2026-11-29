# Design: kongming 直连 LLM 用量归因

## Context

- ADR-007 修订：muniu 为可选端点，官方直连一等公民；compose 默认
  `KM_AGENT_LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1`。
- `apps/api/kongming/control/usage.py` 只上报产品事件，`_FORBIDDEN_KEYS` 禁止 token/cost；
  `runtime-usage-reporting` spec 要求“不向锦官上报 LLM token/费用”。
- LLM 用量只落 `sys_llm_usage`（model/task/prompt/completion/total/latency/status/protocol），
  由 agent 经 `/internal/llm-usage` 上报 API；控制客户端/outbox 在 API 进程。
- 锦官同名 change 已拆开计费与观测：`/ingest/usage` 只认 muniu 计费行；
  `/ingest/events` 接受 `kind=LLM` 非计费事件、可选 model、按 source 聚合。
- 因此生产方需要一个“实际出口”归因：哪些调用经 muniu（muniu 报计费行），哪些直连
  （kongming 报非计费事件）。没有这个归因，任何自动上报都可能双计。

## Goals / Non-Goals

**Goals**

- 直连 LLM 调用可靠、幂等地进入锦官非计费观测；经 muniu 的调用不重复上报。
- 默认关闭，存量 via-muniu 部署零回归；按路由/模型粒度配置。
- 本地 `sys_llm_usage` 与观测不变；控制上报异步、不阻断热路径。

**Non-Goals**

- 不做计费/定价/钱包；不上报提示词/结果/凭据；不改路由/协议/白名单。

## Options Considered

1. **API 级一个开关（control.llm_usage_report），不分路由。**
   - 简单；但混合部署（部分模型经 muniu、部分直连）会双计或漏报。否决。
2. **按调用出口归因 `via`（chosen）。**
   - 模型注册表条目/单模型配置声明 `via=muniu|direct|unknown`；agent 写入用量记录；
     API 只为 `via=direct` 且显式开启的记录生成控制事件。混合路由精确、默认安全。
3. **agent 直接持控制客户端上报。**
   - 需要 agent 侧新增服务身份/outbox/重试，重复 API 已有控制通道；否决。
4. **锦官只读投影拉取 sys_llm_usage。**
   - 只展示、不聚合/配额；且需要第二套读路径；锦官选择事件 lane，本 change 跟随。

## Decision

**归因**

- `multi-model-routing`：注册表条目可选 `via`，取值 `muniu|direct|unknown`（缺省
  unknown）；单模型配置用 `KM_AGENT_LLM_VIA` 声明，缺省 unknown；`via` 不参与路由、
  协议、白名单、上下文窗口判定，只写入用量记录。
- agent 解析每次调用的实际路由后写 `via`；`UsageRecordIn` 同时带稳定 `record_id`
  （UUID，agent 生成）与 `via`；API 的 `sys_llm_usage` 用 `record_id` 作行 ID（幂等），
  新增 `via` 列（追加迁移，旧行 unknown）。

**控制事件**

- 仅当 `control.llm_usage_report=true`（缺省 false）且本地用量 `via=direct`：
  - `kind=LLM`、`metric=llm.tokens`、`quantity=total_tokens`、`unit=tokens`；
  - `model`、`tenantKey`、`occurredAt`、`eventId=record_id`；
  - 不带 prompt/result/cost/credential；`source` 由控制面认证主体（kongming）决定。
- 经 `via=muniu` 或 `unknown` 的调用不生成控制 LLM 事件；muniu 的 `/ingest/usage`
  报计费行，来源唯一。
- API 的 `control.usage_outbox` 复用：`ProductEvent` 增加可选 `kind/quantity/unit/model`
  （默认 PRODUCT/1/event/null）；`send_usage` 映射到 jinguan `usage-events`；旧 payload
  缺字段按默认，重投幂等靠 `event_id`（=record_id）。
- 控制上报异步入队/落 outbox，不阻断 `/internal/llm-usage` 或问答热路径；控制面不可用
  时按现有 1 分钟退避/补发。

**默认与配置**

- `control.llm_usage_report=false` 缺省；直连部署显式开启。
- `via` 缺省 unknown → 不上报，避免存量 via-muniu 部署误开双计；直连路由显式标
  `direct`，muniu 路由显式标 `muniu`。
- 文档/示例：部署者按实际 `KM_AGENT_LLM_BASE_URL`/注册表标注；README/runbook 给出
  直连/muniu 两种配置。

## Risks / Trade-offs

- **双计**：若把 muniu 路由标成 direct 且开启上报，锦官会同时看到非计费事件与 muniu
  计费行。缓解：默认 unknown/off、显式标注、文档、审计；锦官总量按 source 展示可发现。
  计费不受影响（事件 lane 不扣钱包）。
- **事件量**：每次 LLM 调用一条事件；现有批量≤500、outbox 上限、90d 保留；模型基数受
  注册表约束。超预期再评估聚合后上报（不在本 change）。
- **版本滚动**：旧 agent 无 `record_id/via`，API 按 unknown 不转发；旧 API 忽略新字段；
  双向兼容。
- **本地 schema**：`sys_llm_usage` 加列/ID 输入，追加迁移；旧行 unknown；不重算。
- **观测延迟**：控制面不可用时事件积压，不影响本地；恢复补发。

## Migration Plan

greenfield 追加：`sys_llm_usage.via`、ID 由 record_id 输入；控制 outbox payload 兼容旧值；
默认配置关闭。回滚：关闭 `control.llm_usage_report` 即停止上报；列保留；本地观测不变。

## Cross-Repo

- 消费方：kongming；提供方：jinguan 同名 `llm-usage-provenance`（usage-events schema/
  non-billable rule）；muniu 同名 change 只修正“计费行唯一来源”表述。
- 上线顺序：jinguan 接收面（可先接受）→ kongming 关闭态发布 → 开启直连上报 → muniu
  无需变更；契约 harness 三仓必跑。
# Proposal: add-session-context-summary(会话前情摘要,补上下文压缩缺口)

## Why

多轮对话目前只携带最近 5 条 user 问句原文(chat spec「多轮上下文后端补全」,
`HISTORY_FILL_LIMIT = 5`),第 6 轮以前的对话信息对模型不可见——用户早期给过的
限定条件、早期问答得到的数据结论,在长会话里全部丢失。现有机制只有「裁剪」
没有「摘要」:提示词超预算按优先级裁证据段(graph/budget.py),观察结果截断
20 行/2000 字符,均不解决「更早轮次信息消失」。

业界主流(Claude Code /compact、Anthropic 服务端压缩、LangGraph
SummarizationNode、Letta compaction)已成定式的做法是「摘要旧的 + 逐字保留
最近若干条」,并配三条纪律:触发按阈值、摘要有界重试且失败不编造、原文留在
数据库不动。本变更按该定式补齐缺口。

## What Changes

- **会话级滚动摘要**:落库会话在轮次终态后由后台任务判定「未摘要消息规模
  (条数或估算 token)达阈值」时生成/滚动更新前情摘要——旧摘要并入新摘要,
  覆盖已滚出近期窗口的轮次(问句与回答要点);逐字保留的近期窗口行为不变。
- **存储**:摘要与水位(已摘要到的消息)存 `chat_session` 行新列,走新 Alembic
  迁移(ADR-004);并发更新以版本条件收口,SHALL NOT 双写。
- **生成纪律**:LLM 调用有界重试(≤2);最终失败保持既有摘要并记日志——
  SHALL NOT 编造摘要、SHALL NOT 阻断问答主链路;生成/失败计入诊断信息。
- **注入**:prepare 补全 history 时,存在摘要则会话摘要随 history 一并传给
  Agent 面(内部回调新增可选字段,两侧同步);Agent 提示词新增「对话前情摘要」
  段,纳入既有预算收敛分段体系(可裁段层级)。显式 history 优先语义不变,
  近期 5 条问句原文窗口不变。
- **基线纪律**:提示词资产变化,prompt 指纹变化,按 eval spec 重跑评估基线。

## Non-goals

- 不做 Agent 单轮内部消息压缩:轮内已有工具轮数上限与观察截断,单轮有界。
- 不改任务通道:每步状态独立、步内有界,无此缺口。
- 不改近期窗口语义:仍为最近 5 条问句原文;「把回答并入近期窗口」另行立项,
  本变更摘要只覆盖更早轮次。
- 不提供手动触发指令(如 /compact)与摘要展示 UI:内部机制,无用户面。
- 不做跨会话长期记忆:agent-memory 域已覆盖,摘要仅会话内。
- 不接 API 服务端会话与压缩(OpenAI/Anthropic 形态),不引入新外部依赖。
- 不改多轮召回的历史继承路(rag 域),该路仍按问句口径工作。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `chat`:「多轮上下文后端补全」扩展为「近期窗口 + 前情摘要」——补全语义新增
  摘要携带;新增摘要生命周期要求(触发、滚动更新、失败兜底、诊断)。

## Impact

- `apps/api/kongming/chat/`:service(history 补全与后台生成任务)、finalize、
  repository(摘要读写与版本收口);新迁移加 `chat_session` 三列(ADR-004)。
- `apps/agent/kongming_agent/`:内部回调请求新增可选字段(ADR-002 信任边界
  不变,零凭证不动);提示词装配新增摘要段,budget 分段接入;prompt 指纹变化。
- 内部回调契约(api↔agent)两侧手工同步;公开 OpenAPI 契约零变化
  (ADR-005 不触发)。
- 评估:提示词变更触发基线重跑(multiturn 层为重点观察对象)。

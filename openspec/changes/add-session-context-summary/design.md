# Design

## Context

现状(证据见 proposal):`apps/api/kongming/chat/service.py` 的
`_record_user_turn` 以 `HISTORY_FILL_LIMIT = 5` 从 `chat_message` 补全最近
5 条 user 问句;agent 侧 `graph/react/nodes.py` 再截 `[-5:]`;
`graph/budget.py` 的 `converge` 已有分段预算体系(Segment priority/lines,
不可切段 + 可裁段);finalize 管线已有后台任务挂载先例(标题改写、隐式记忆,
均 `spawn_background`)。记忆注入(memory_hint)已有独立通道,与本变更互不
替代:记忆是跨会话资产,摘要是会话内上下文。

## Goals / Non-Goals

**Goals:**

- 长会话中,滚出近期窗口的轮次信息(用户限定条件、早期数据结论)以摘要形态
  继续对模型可见。
- 摘要生成完全离线化:问答主链路时延与可用性零影响。
- 失败行为可控:不编造、不阻断、有留痕。

**Non-Goals:**

- 近期窗口内携带 assistant 回答(另行评估,涉及每轮 token 成本与多轮基线)。
- 摘要的用户可见形态(编辑/查看)。
- react 图内部消息列表压缩(单轮有界)。

## Decisions

### D1 存储:`chat_session` 行新列,不建新表

摘要与会话 1:1 且同生命周期(会话删除即消失),新列最贴形;独立表无 join
收益,Redis 与「落库会话状态」的持久性语义不符。新列(ADR-004 新迁移,
一次建全):

- `context_summary TEXT NULL` — 当前摘要正文
- `summary_watermark UUID NULL` — 已摘要到的最后一条消息 id(uuid7 单调,
  水位后消息即未摘要窗口)
- `summary_revision INTEGER NOT NULL DEFAULT 0` — 版本号,CAS 收口并发

备选(独立表/Redis)否决理由如上。水位用消息 id 而非计数:计数在并发轮次
下会漂移,id 是确定序。

### D2 触发与生成:finalize 后台任务,阈值判定离线化

终态落库路径上已有后台挂载点,摘要任务同挂(与标题改写同级)。触发条件:
水位后消息条数 ≥ `KM_SESSION_SUMMARY_MIN_MESSAGES`(缺省 6)或估算 token
≥ `KM_SESSION_SUMMARY_MAX_TOKENS`(缺省 2000,复用 `budget.estimate_tokens`
口径)。缺省值原则:阈值宁高勿低——摘要是有损压缩,触发晚一点不丢近期信息,
只少省一点。

生成输入:旧摘要(如有,标注为「此前概要」)+ 水位后消息(问句与回答要点,
assistant 行取 summary 字段截断,SHALL NOT 喂全量 rows);输出上限约 500
token 估算,超限截断。模型走既有 LLM 客户端(task=SUMMARIZE,用量自动入
`sys_llm_usage`)。

写入:`UPDATE chat_session SET ... WHERE summary_revision = :seen` ——
并发冲突(另一轮的摘要任务先写入)时放弃本次结果,下一触发点自然把新窗口
折叠进来;SHALL NOT 重读重写硬拼。

### D3 注入:内部回调可选字段 + 提示词可裁段

`prepare` 组装 `history_summary`(无则空串),经内部查询回调新增可选字段
传 agent(两侧同步;ADR-002 边界不变——仍是 api→agent 单向回调,无凭证)。
Agent 侧:

- react 链路:`initial_user_prompt` 新增摘要段(位于 history 问句列表之前,
  标注「以下是更早轮次概要」);`[-5:]` 切片逻辑不变,摘要不进该切片。
- 主图链路:understand/generate 提示词同位新增。
- budget 分段:摘要段 priority>0(可裁,优先级高于证据段尾部、低于纪律段),
  超预算先裁证据尾行再裁摘要;被裁计入 `BudgetResult.cut`(可观测)。

prompt 指纹变化,评估基线重跑(multiturn 层重点核对)。

### D4 失败兜底:有限重试,终败保持旧值

重试 ≤2(复用 retry 模块口径);终败仅 `log.warning`,不写库、不占位。
下一触发点基于最新水位重试,天然幂等。

### D5 隐私边界:摘要=消息派生物,随会话行生存

摘要全部来自已过护栏并落库的消息,存储位置与会话行同级,会话删除级联消失;
不复制 memory 域的敏感词拒落闸(该闸针对「跨会话长期资产」的显式写入,
会话内派生物不适用)。边界登记:若未来摘要支持跨会话共享,必须先过
contains_sensitive 同级闸。

## Risks / Trade-offs

- [摘要失真误导后续轮次] → 摘要模板约束「保留限定条件与数据结论,不外推」;
  multiturn 基线重跑观察;阈值宁高勿低减少压缩频次。
- [每会话新增一次 LLM 调用成本] → 阈值触发,长会话才付;用量入
  sys_llm_usage 可观测(task=SUMMARIZE 可单独聚合)。
- [并发轮次同时触发生成] → revision CAS,败者放弃;无锁竞争成本。

## Migration Plan

新迁移加三列(nullable/default,无需回填——无摘要会话行为与现状逐字一致)。
回滚:代码路径关闭即回到现状,列闲置无害。

## Open Questions

无(阈值缺省值可在实施期按 multiturn 实测微调,不影响契约)。

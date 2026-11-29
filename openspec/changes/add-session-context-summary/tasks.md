# Tasks: add-session-context-summary

## 1. 迁移与读写

- [ ] 1.1 新迁移 `0075_session_context_summary`:`chat_session` 加
      `context_summary TEXT NULL` / `summary_watermark UUID NULL` /
      `summary_revision INTEGER NOT NULL DEFAULT 0`(ADR-004 一次建全)
- [ ] 1.2 repository 增摘要读写:水位后消息批量读取(问句 + assistant 摘要
      字段截断)、CAS 更新(`WHERE summary_revision = :seen`),含失败测试
- [ ] 1.3 触发判定纯函数(条数/估算 token 阈值,复用 budget.estimate_tokens)
      + 单测(边界:恰达阈值、水位后无消息)

## 2. 生成管线(测试先行)

- [ ] 2.1 先写失败测试:摘要任务(假 LLM)——首次生成、滚动并入旧摘要、
      revision 冲突放弃、LLM 失败重试 ≤2 后保持旧值并告警、persist=false
      不触发、临时对话零读写
- [ ] 2.2 实现 finalize 后台摘要任务(与标题改写同挂载点),摘要模板约束
      「保留限定条件与数据结论,不外推」,输出超限截断
- [ ] 2.3 诊断信息:生成/失败/是否注入计入日志与消息 meta(失败不计入
      stage_trace 公开面,走日志)

## 3. 注入链路

- [ ] 3.1 prepare 组装 history_summary;内部回调(api client + agent 入口)
      新增可选字段,两侧同步;显式 history 优先时不携带
- [ ] 3.2 agent 提示词装配:react `initial_user_prompt` 与主图
      understand/generate 新增「对话前情摘要」段;摘要不进 `[-5:]` 切片
- [ ] 3.3 budget 分段接入:摘要段 priority>0,裁剪顺序=证据尾行先于摘要;
      被裁计入 cut;单测覆盖「摘要+证据同超预算」收敛序

## 4. 验证与基线

- [ ] 4.1 集成测试:多轮会话跨阈值后,第 N+1 轮请求上下文含摘要(端到端)
- [ ] 4.2 重跑评估 multiturn + full 基线,记录新指纹与四组分数(eval spec
      基线纪律),摘要开关 A/B 对照(开不劣于关)
- [ ] 4.3 `make check` 全套;`.env.example` 补两个阈值变量说明

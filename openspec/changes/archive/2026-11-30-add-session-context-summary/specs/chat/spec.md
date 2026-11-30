# Spec Delta(chat)

## MODIFIED Requirements

### Requirement: 多轮上下文后端补全

显式 history 优先:请求携带非空 history 时直接使用;未携带或为空且
session_id 非空时,控制面 SHALL 从该会话消息表取最近 5 条 user 问句补全
history,传给 Agent 的 understand 节点做指代消解。临时对话 SHALL 由调用方
显式声明(persist=false),缺省行为是自动新建会话并落库——「不传 sessionId
即临时对话」与「首次问答自动新建会话」GIVEN 重叠,以显式声明为准消除歧义。

落库会话存在前情摘要时,控制面 SHALL 随补全一并携带该摘要(标注为更早轮次
概要);近期窗口 SHALL 保持问句原文形态。显式 history 优先生效的轮次,
后端补全与摘要 SHALL NOT 参与。

#### Scenario: sessionId 非空时后端补全 history
- GIVEN 前端传 sessionId 但未传 history
- WHEN 控制面处理查询
- THEN 从消息表取最近 5 条 user 问句作 history,传给 Agent 指代消解

#### Scenario: 显式 history 优先于后端补全
- GIVEN 请求同时携带 sessionId 与非空 history
- WHEN 控制面处理查询
- THEN 使用请求携带的 history,不做后端补全

#### Scenario: 不传 sessionId 的临时对话兼容
- GIVEN 调用方不传 sessionId
- WHEN 查询
- THEN 行为与常规查询一致:缺省自动新建会话并落库(与「首次问答自动新建
  会话」同一行为);仅当显式声明 persist=false 时才不新建会话、不落消息
  (临时对话),history 仍可由调用方显式传

#### Scenario: 摘要随补全下发
- GIVEN 落库会话已积累 10 轮,前 5 轮已折叠进摘要
- WHEN 用户发起第 11 问(未携带显式 history)
- THEN 下发上下文=最近 5 条问句原文 + 前情摘要(标注为更早轮次概要)

## ADDED Requirements

### Requirement: 会话前情摘要生命周期

落库轮次终态后,控制面 SHALL 在后台判定「未摘要消息规模(条数或估算
token)达阈值」时生成或滚动更新该会话的前情摘要:旧摘要 SHALL 并入新摘要
而非丢弃重写,逐字保留的近期窗口不进摘要;并发更新 SHALL 以版本条件收口
(SHALL NOT 双写)。生成 SHALL 有限重试;最终失败 SHALL 保持既有摘要并留痕,
SHALL NOT 编造内容、SHALL NOT 阻断问答主链路。摘要是否生成、是否注入本轮
SHALL 计入诊断信息。临时对话(persist=false)SHALL NOT 读写摘要。

#### Scenario: 未达阈值不生成
- GIVEN 落库会话仅 3 轮,未摘要规模低于阈值
- WHEN 本轮终态落库
- THEN 不触发摘要生成,会话无摘要,下一轮补全不含摘要

#### Scenario: 生成失败保持旧摘要
- GIVEN 会话已有旧摘要,滚动更新生成持续失败
- WHEN 后台任务收口
- THEN 摘要保持旧值,后续问答不受影响,失败留痕可诊断

#### Scenario: 并发更新不双写
- GIVEN 两轮问答几乎同时触发摘要生成
- WHEN 两者先后尝试写入
- THEN 恰有一份生效,败者放弃且不覆盖胜者结果

#### Scenario: 临时对话无摘要
- GIVEN persist=false 的临时对话
- WHEN 问答终态
- THEN 不生成摘要,补全不含摘要

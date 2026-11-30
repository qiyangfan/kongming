# Spec Delta(query-streaming)

## RENAMED Requirements

- FROM: `### Requirement: 断线续存`
- TO: `### Requirement: 断线续存(含重看)`

## MODIFIED Requirements

### Requirement: 断线续存(含重看)

流式问答进行中前端脱离接收(网络中断、刷新页面、切换会话/租户/数据源或
离开页面;不含用户经显式停止发起的取消)时,控制面 SHALL 继续消费
Agent 面流至终态,assistant 消息/成功回写/审计 SHALL 照常落库;用户重进
会话可见完整结果。断线后 SHALL NOT 重发、不补偿(重进会话走历史回显)。
用户经显式停止发起的取消不走本要求,见「取消的执行效果与终态」。

**重看**:控制面 SHALL 将该轮已下发公开帧镜像至共享缓存(镜像失败
SHALL NOT 影响直播),缓存保留至终态后宽限期。前端 SHALL 可经重看端点补看
已发帧并续读至终态帧(事件类型与公开事件协议同形);端点 SHALL 校验会话
归属,无在途轮且缓存不可用时同形拒绝。重看不可用时,前端 SHALL 以有界间隔
回查消息历史直至该轮终态出现,超时 SHALL 停止(SHALL NOT 无限轮询),回查
SHALL 只依赖既有历史端点。

#### Scenario: 前端断开后落库照常
- GIVEN 流式问答进行中
- WHEN 前端断开连接(非后端故障)
- THEN 控制面继续消费至终态,assistant 消息照常落库
- AND 用户重进会话可见完整结果

#### Scenario: 主动取消不等同于后端中止
- GIVEN 用户在流式问答进行中离开页面或切换会话/租户/数据源(未经停止按钮)
- WHEN 前端中止连接
- THEN 不发起取消,Agent 面图执行与落库不受影响(照常跑完)

#### Scenario: 刷新后本轮终态自行出现(078)
- GIVEN 用户在流式进行中刷新页面,停留在同一会话,该会话末条为 user 问句
- WHEN 前端先请求重看端点,不可用时回查消息历史
- THEN 重看可用时补看已发帧并续读至终态帧;不可用时该轮落库完成后,
  assistant 应答在有限次回查内自行出现

#### Scenario: 回查有界
- GIVEN 末条为 user 问句且回查已达上限仍无 assistant 应答
- WHEN 上限耗尽
- THEN 停止回查并按既有失败/待重试口径呈现,不持续发起请求

#### Scenario: 重看越权同形拒绝
- GIVEN 用户请求重看他人会话的当前轮
- WHEN 归属校验
- THEN 与「会话不存在」同形拒绝,不泄露存在性

#### Scenario: 缓存过期回落回查
- GIVEN 某轮已终态且超出重放缓存宽限期
- WHEN 前端请求重看端点
- THEN 同形拒绝;前端回落有界回查,从历史端点取得已落库结果

## ADDED Requirements

### Requirement: 轮状态与崩溃收尾

每一落库流式问答轮 SHALL 在进程外持有轮状态记录(trace 唯一):开答前写入
在途态;result/失败/取消三类收敛点 SHALL 将其更新为对应终态(轮终态与消息
终态 SHALL NOT 分叉)。控制面启动时 SHALL 扫描悬空在途轮并收尾:落 FAILED
回答行(复用既有失败友好文案与三态映射)、轮状态置终态、清对应重放缓存;
扫描 SHALL 逐行原子认领,多实例并发启动 SHALL NOT 双写收尾。取消端点对已
收尾轮 SHALL 按落库结果应答。同步非流式端点 SHALL NOT 建轮状态行。

#### Scenario: 崩溃后重启收尾
- GIVEN api 进程在一轮流式问答中途崩溃,在途行滞留
- WHEN api 重启完成启动扫描
- THEN 该轮被认领:落 FAILED 回答行(友好文案)、轮状态置终态、缓存清除
- AND 用户重进会话可见该问句带失败应答,非永久悬空

#### Scenario: 收敛点更新轮状态
- GIVEN 一轮流式问答分别以成功/失败/用户取消收敛
- WHEN 各收敛点落库
- THEN 轮状态同步更新为对应终态,与消息终态一致

#### Scenario: 多实例并发扫描不双写
- GIVEN 两实例同时重启并同时扫描到同一悬空轮
- WHEN 各自尝试认领
- THEN 恰有一实例认领成功并收尾,FAILED 行恰一条

#### Scenario: 崩溃轮取消应答落库结果
- GIVEN 某轮已被启动扫描收尾为失败终态
- WHEN 对该 trace 发起取消
- THEN 按落库结果应答,不报「轮不存在」

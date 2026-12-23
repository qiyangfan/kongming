# sql-workload-analysis 能力域

## Purpose

负载分析面:以孔明自身审计的 PASS 执行样本为输入的查询负载分析——输入构建、
阈值显式性、报告三态与保密边界、管理台页面与权限口径的行为契约在此立约;
不连接业务库采集,不产生任何拦截或限流动作。

## Requirements

### Requirement: 负载分析输入构建

负载分析 SHALL 只消费孔明自己审计表中的 PASS 执行记录:按数据源与时间窗筛选后导入
单次执行样本(SQL 原文为实际执行形态、耗时、来源标识=审计行标识),时间戳只用于
时间窗筛选;BLOCKED/ERROR 行 SHALL NOT 纳入耗时样本。SHALL NOT 连接业务库采集、
SHALL NOT 虚构聚合观测。单次请求的记录数与载荷超上限 SHALL 拒绝整批并明确报错,
SHALL NOT 静默截断或只分析部分后报完整成功。

#### Scenario: 只导入 PASS 样本
- GIVEN 时间窗内该数据源既有 PASS 也有 BLOCKED/ERROR 审计行
- WHEN 构建负载输入并分析
- THEN 每条 PASS 样本保留来源标识, BLOCKED/ERROR 行不作为耗时证据

#### Scenario: 超上限拒绝整批
- GIVEN 时间窗内审计行数超过请求上限
- WHEN 请求分析
- THEN 返回明确输入错误,不产生部分报告

#### Scenario: 读取期间样本被归档
- GIVEN 元数据查询已选出审计行
- WHEN 读取 SQL 原文前,其中一条审计行被并发归档删除
- THEN 返回 409 冲突错误,不得生成只含剩余行的报告

### Requirement: 阈值由调用方定义

慢查询类阈值发现 SHALL 只对请求显式给定的指标、口径与阈值产生:系统 SHALL NOT
内置统一慢查询阈值,SHALL NOT 用未配置的代理指标推断慢 SQL;未配置阈值时
SHALL 保留耗时事实但不产生阈值发现。不同单位/口径的指标 SHALL NOT 互相换算
或合成为综合分数;排序 SHALL 只按请求显式选定的单一指标进行,缺该指标的
组列为不可排序而非以他值代替。

#### Scenario: 显式阈值产生发现
- GIVEN 请求配置「执行耗时 > 1000ms」阈值且存在 1200ms 样本
- WHEN 分析
- THEN 产生阈值发现,列明观察值、阈值与口径,不改任何审计记录

#### Scenario: 未配置阈值不推断慢 SQL
- GIVEN 请求未配置任何阈值
- WHEN 分析
- THEN 报告保留耗时事实但无阈值发现,不出现「慢查询」结论

### Requirement: 报告状态与保密边界

负载分析结果 SHALL 区分三态:未命中(PASS)、需性能复核(BLOCKED,含阈值命中
或样本/指标完整度缺口)、输入错误(ERROR);需复核 SHALL NOT 被表述为安全拦截,
SHALL NOT 产生任何拦截或限流动作。报告 SHALL NOT 回显 SQL 原文或字面量,
仅输出查询指纹与结构化字段;同一输入 SHALL 产出确定性一致的报告。

#### Scenario: 完整度缺口需复核
- GIVEN 样本被抽样或必要指标缺失
- WHEN 分析
- THEN 报告状态为需复核并列出完整度缺口,即使无观察值超阈

#### Scenario: 报告不回显原文
- GIVEN 样本 SQL 含字面量
- WHEN 分析并呈现
- THEN 页面只见查询指纹与结构化字段,无 SQL 原文与字面量

### Requirement: 负载分析页与权限口径

管理台 SHALL 提供负载分析页:选择数据源、时间窗、阈值与排序指标后请求分析,
呈现阈值发现、指纹、样本覆盖与完整度缺口;页面 SHALL 只读,租户可见性
SHALL 沿用观测面既有口径(data_scope=ALL 可显式筛租户,其余按绑定租户收敛)。

#### Scenario: 观测面租户收敛
- GIVEN 无跨租户视角的调用方
- WHEN 请求负载分析
- THEN 可见范围收敛到其绑定租户的数据源,越权数据源不可选不可见

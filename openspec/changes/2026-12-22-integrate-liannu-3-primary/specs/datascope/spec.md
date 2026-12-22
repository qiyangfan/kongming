# datascope spec delta(2026-12-22-integrate-liannu-3-primary)

## ADDED Requirements

### Requirement: 行级过滤可注入性前置闸

判定权威形态下,行级过滤改写前系统 SHALL 先经安全引擎确认过滤可安全注入;
引擎判定不可注入 SHALL fail-closed 拒绝(不得静默漂成不过滤);引擎异常 SHALL
降级为仅内置改写(留痕,不阻断)。改写产物(最终 SQL 与绑定参数)SHALL 仍由
既有改写器生成,前置闸 SHALL NOT 引入第二份产线;过滤参数数量与范围值个数
SHALL 一致。

#### Scenario: 引擎确认可注入后改写

- GIVEN 引擎判定过滤谓词可注入语句主表
- WHEN 执行行级过滤改写
- THEN 产物由既有改写器生成,绑定参数数量与范围值一致

#### Scenario: 引擎判定不可注入 fail-closed

- GIVEN 引擎报告谓词不可注入(无主表等)
- WHEN 到达改写路由
- THEN 拒绝并落原因(含问题码),不静默放行

#### Scenario: 引擎异常降级内置改写

- GIVEN 引擎调用异常
- WHEN 执行行级过滤改写
- THEN 降级为仅内置改写,不阻断,留痕

# sql-execution spec delta(2026-12-22-integrate-liannu-3-primary)

## ADDED Requirements

### Requirement: 安全引擎权威判定

控制面执行路由与 Agent 面生成侧预检的只读判定 SHALL 默认以可插拔安全引擎为
权威判定面;本地内置路径 SHALL 保留为引擎缺失、启动自检失败或运行期异常时的
降级回退。降级 SHALL NOT 阻断请求或启动(告警与计数留痕);运行期引擎异常的
降级 SHALL 收敛在该请求内。并行对拍观测形态(双跑比对、内置权威)SHALL 作为
配置选项保留。

#### Scenario: 引擎权威判定生效

- GIVEN 安全引擎可用且启动自检通过
- WHEN 执行路由判定 SQL
- THEN 判定结论由安全引擎产生,内置路径不参与结论

#### Scenario: 引擎运行期异常请求级降级

- GIVEN 运行期引擎调用抛出异常
- WHEN 本请求继续判定
- THEN 本请求回落内置路径且判定语义不变,降级留痕计数

#### Scenario: 引擎缺失降级不阻断启动

- GIVEN 引擎包缺失或启动自检失败
- WHEN 服务启动
- THEN 启动不阻断,判定管线降级内置路径并告警

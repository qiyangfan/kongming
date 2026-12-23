# sql-execution spec delta(2026-12-22-column-rules-masking)

## ADDED Requirements

### Requirement: 列级权限与脱敏防线

数据源配置了列级规则时,执行路由 SHALL 在行级过滤的同时施加列级权限:有行级
过滤的用户请求 SHALL 经引擎将行过滤与列规则一并注入,无行级过滤的系统请求
SHALL 走列级放行通道;两者都 SHALL 以引擎产物为最终执行 SQL,产物自检(再判定
通过)由引擎保证。命中拒绝列/违反限额 SHALL 拒绝并落审计(verdict=BLOCKED,
reason 含判定码);需要目录而目录缺失或不完整 SHALL fail-closed(verdict=ERROR,
reason 含 CATALOG_REQUIRED),SHALL NOT 放行未脱敏的列。列级约束对系统调用
(无 user_id)同样生效——它是数据源级防线,不随调用者身份豁免。未配置列规则的
数据源 SHALL 走既有防线顺序,产物与参数命名逐字节不变。

#### Scenario: 拒绝列出现在任何位置被拦
- GIVEN 数据源配置列规则「标签 pii 的列:拒绝」且目录含该列
- WHEN 请求 SQL 在选择项、条件或星号展开中引用该列
- THEN verdict=BLOCKED,reason 含 COLUMN_DENIED,SQL 不执行,审计落库

#### Scenario: 脱敏产物执行且输出列名不变
- GIVEN 数据源配置列规则「*_phone 列:脱敏(保留首尾)」
- WHEN 请求 SQL 选择该列
- THEN 实际执行的是引擎脱敏产物,输出列名保持原名,参数按名绑定执行成功

#### Scenario: 目录缺失 fail-closed
- GIVEN 数据源配置了列规则但目录未构建或对涉及表不完整
- WHEN 请求到达执行路由
- THEN verdict=ERROR,reason 含 CATALOG_REQUIRED,不产出可执行 SQL,审计落库

#### Scenario: 系统调用仍受列级约束
- GIVEN 数据源配置列规则,请求不携带 user_id
- WHEN 请求引用拒绝列
- THEN 同样 BLOCKED(reason 含 COLUMN_DENIED),不因系统调用豁免

#### Scenario: 未配置列规则的数据源管线不变
- GIVEN 数据源未配置任何列规则
- WHEN 请求走行级过滤
- THEN 防线顺序、产物形态与参数命名与接入前逐字节一致,不要求目录

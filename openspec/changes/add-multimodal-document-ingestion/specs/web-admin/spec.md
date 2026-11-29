# Spec Delta(web-admin)

## ADDED Requirements

### Requirement: 知识文档异步导入

知识文档区 SHALL 支持创建异步导入作业并展示 QUEUED、RUNNING、
SUCCEEDED、FAILED、CANCELLED 状态;运行中 SHALL 展示已处理页数/总页数,
终态 SHALL 停止轮询。失败 SHALL 展示可行动错误(provider 未配置、页数
超限、结构校验失败等)与重试/取消入口;成功后 SHALL 刷新文档列表并显示
页数与解析档。开关关闭或作业不可用时 SHALL 保留旧同步上传入口,不得
出现两套文档列表或静默失败。

#### Scenario: 上传后显示进度

- GIVEN 管理员在知识文档区选择支持矩阵内的文件
- WHEN 创建导入作业成功
- THEN 页面显示作业状态与页进度,并持续到终态

#### Scenario: 失败可行动

- GIVEN 导入因 provider 未配置或单页失败终止
- WHEN 页面收到终态
- THEN 显示具体错误与重试/取消入口,旧文档列表不被破坏

#### Scenario: 成功刷新

- GIVEN 作业 SUCCEEDED
- WHEN 页面结束轮询
- THEN 文档列表刷新并显示页数/解析档

#### Scenario: 兼容回退

- GIVEN 新导入开关关闭
- WHEN 管理员上传文档
- THEN 仍可使用旧同步上传入口,行为与原页面一致

#### Scenario: 移动端形态

- GIVEN 375px 窄屏查看导入状态/错误
- WHEN 页面渲染
- THEN 状态与操作可用,对话框为全屏形态,无页面级横向溢出

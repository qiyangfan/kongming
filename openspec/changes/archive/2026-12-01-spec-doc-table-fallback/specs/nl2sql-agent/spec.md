# Spec Delta(nl2sql-agent)

## ADDED Requirements

### Requirement: 生成器判无表后的文档回退

数据意图问句在 generate 以 NO_RELEVANT_TABLE 哨兵结束时,若 retrieve 已取得文档
命中(doc_hints 非空)且问句带文档/表格线索(文档、附件、PDF、扫描、表格、表中、
表里、截图、图片),SHALL 转入 doc_answer 按文档作答;否则 SHALL 以失败终态结束,
SHALL NOT 执行 SQL。文档回答没有可引用来源时 SHALL 保持数据态 NO_DATA,SHALL NOT
把「文档未提及」包装成成功终态。该回退 SHALL NOT 改变生成器判有表时的既有路径。

#### Scenario: 文档里的表格题回退到文档回答

- GIVEN 问句「价目表中 Alpha 的押金和数量是多少」,数据源里没有对应表,文档通道命中价目表
- WHEN 生成器以 NO_RELEVANT_TABLE 结束
- THEN 转入 doc_answer,回答按文档内容并带来源

#### Scenario: 数据问题无表且文档未覆盖

- GIVEN 问句带「表中」线索,生成器判无表,文档命中与问句无关
- WHEN doc_answer 执行
- THEN 没有可引用来源,终态为数据态 NO_DATA

#### Scenario: 无文档/表格线索不回退

- GIVEN 生成器以 NO_RELEVANT_TABLE 结束,问句不含文档/表格线索
- WHEN 路由
- THEN 以失败终态结束,不进 doc_answer

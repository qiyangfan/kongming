# Spec Delta(rag)

## ADDED Requirements

### Requirement: 召回剔除图里已没有的表

表说明向量路与全文路召回前 SHALL 读取该数据源的结构图;图完整时各路 SHALL
多取候选(名额的两倍),并剔除图管辖 schema 内已不是真实表的命中(已删除、改名
或分区子表的索引残留),再融合与截断。图管辖外的 schema 图无从判断,SHALL 保留。
图不可用、不完整或未注入读取端口时,名额与命中 SHALL 保持原样。SHALL NOT 自动
删除索引行。

#### Scenario: 分区子表残留不占名额

- GIVEN 索引里有支付表的按月分区子表行,而结构图里只有支付表
- WHEN 问句召回命中分区子表
- THEN 分区子表被剔除,后续真实表补入 top-K

#### Scenario: 管辖外 schema 的命中保留

- GIVEN 命中表的 schema 不在结构图管辖范围
- WHEN 召回
- THEN 该命中保留,提示词与图口径一致

#### Scenario: 图不可用时保持原样

- GIVEN 结构图采集失败或不完整
- WHEN 召回
- THEN 名额与命中与未引入该规则时相同

#### Scenario: 召回试跑同一口径

- GIVEN 管理面调用召回试跑
- WHEN 命中含索引残留
- THEN 试跑输出与生产召回一样剔除残留行

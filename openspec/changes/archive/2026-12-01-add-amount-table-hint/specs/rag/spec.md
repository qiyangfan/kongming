# Spec Delta(rag)

## ADDED Requirements

### Requirement: 交易金额问题的金额表补入

问句要求收入、实付一类交易金额且未声明按定价口径时,若已召回表中有事件表,
而图中存在指向该事件表、尚未进入 `schema_hint` 的金额角色表,系统 SHALL 把该
金额表以尾部追加方式补入 `schema_hint`,并在 `relations_hint` 携带它指向事件表
的 JOIN 路径。金额表已在清单、图不完整、没有已召回事件表、问句含定价口径或
补入数量超过上限时,SHALL NOT 继续补入;SHALL NOT 按表名或列名猜测金额表。

#### Scenario: 问收入补入金额表

- GIVEN 已召回租赁记录等事件表,支付表为金额角色且外键指向该事件表,但未进入清单
- WHEN 问句要求按门店统计租金收入
- THEN `schema_hint` 尾部出现支付表的结构行
- AND `relations_hint` 包含支付表指向租赁记录的 JOIN 路径

#### Scenario: 非交易金额问句不补

- GIVEN 同上
- WHEN 问句只统计租赁笔数,或写明按定价折算
- THEN 不补入金额表

#### Scenario: 金额表已在清单或无事件表不补

- GIVEN 支付表已在清单,或已召回表里没有事件表
- WHEN 问句要求统计收入
- THEN 不重复补入

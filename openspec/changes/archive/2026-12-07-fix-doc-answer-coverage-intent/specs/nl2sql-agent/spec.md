## ADDED Requirements

### Requirement: 文档规则类并列问句不澄清

意图路由提示对 knowledge/fused 意图的问句,含「分别/各自/各类/不同」
等分类或并列线索且问的是文档记载的规则、比例、费用、流程或定义时,
SHALL 判定为不需要澄清,不得要求用户先补充资料中按类别列明的信息;
含「看看/分析/趋势/情况」等开放表述时 SHALL 保留既有澄清判定。模型
失败、低置信或输出不可解析时仍按既有 fail-open 回退。

#### Scenario: 规则类并列问句不早退

- **GIVEN** 单轮问句「设备损坏的赔偿比例分别怎么算」且问的是文档规则
- **WHEN** 意图路由判定
- **THEN** 判为 knowledge 且不输出澄清反问,照常检索文档作答

#### Scenario: 开放表述仍澄清

- **GIVEN** knowledge 问句为「帮我看看不同门店的情况」且缺关键口径
- **WHEN** 路由模型判定 ambiguous=true
- **THEN** 保留既有澄清反问

#### Scenario: 数据意图澄清规则不变

- **GIVEN** data 意图问句「帮我看看销售情况」
- **WHEN** 路由模型判定 ambiguous=true
- **THEN** 既有数据指标抑制与澄清规则不变

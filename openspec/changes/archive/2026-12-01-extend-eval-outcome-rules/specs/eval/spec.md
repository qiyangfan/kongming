# Spec Delta(eval)

## ADDED Requirements

### Requirement: 澄清轮通过与严格口径对照

单轮题目与多轮的每一轮 SHALL 可声明 `accept_clarify`:该题的问句口径本身两可,
响应为澄清轮(`fallback_type=CLARIFY`,系统反问、本轮不执行 SQL)时按宽松通过计,
SHALL NOT 计入严格分与表命中的分母调整;通用失败与答错 SHALL 照常判失败。失败
明细 SHALL 带出响应的兜底轮分类,反问与通用失败在明细里可区分。未声明该字段的题目,澄清轮
SHALL 判失败。全量评测 SHALL 在失败明细之后输出严格口径对照:宽松通过的题中
严格未过或表未命中的,SHALL 逐题列出 gold_sql、生成 SQL、两侧前三行与重试次数。

#### Scenario: 声明可澄清的题遇到反问

- GIVEN 题目声明 `accept_clarify`,系统就门店归属反问且未出 SQL
- WHEN 评估判定
- THEN 宽松通过,不计严格分

#### Scenario: 未声明的题遇到反问

- GIVEN 题目未声明 `accept_clarify`,系统以澄清轮结束
- WHEN 评估判定
- THEN 判失败并输出明细

#### Scenario: 宽松通过但严格未过

- GIVEN 生成结果数值与 gold 一致但行形态不同
- WHEN 全量评测输出
- THEN 统计行之后列出该题的 gold_sql、生成 SQL 与两侧前三行

#### Scenario: 多轮中的单轮反问

- GIVEN 多轮题的某一轮声明 `accept_clarify`,该轮系统反问
- WHEN 评估判定
- THEN 该轮按通过计,后续轮次照常以历史续问

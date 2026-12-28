# Proposal

## Why

T5.2 放行裁决(2026-12-28,见 docs/HANDOFF.md)后,唯一宽松失败 `olist_016` 定性为
题面歧义 + 采样边界:「每种商品类目」对 NULL 类目行两读皆可(gold 含 NULL 组 74 行,
模型采样到排除读法 73 行;2026-10-10 与 2026-12-17 两次采样落败),与被测系统
(kongming 生成侧、muniu 网关)无关。歧义题留在题库里会持续制造单题噪声,沿
`sakila_semantic_001` 消歧先例(2026-11-26「按月→按租赁月份」)修正题面。

## What Changes

- `apps/api/evals/olist.yaml` olist_016 问句显式钉死读法:「类目为空的商品也单独计为
  一组」;gold 口径不变(含 NULL 组);`#` 注释块记录歧义依据与两次落败史。
- 题面变更即换提示词指纹(45570e5e → 新),下次全量评测起以新指纹立基线
  (deepseek-chat via muniu 时代整体基线,含多轮——见 docs/HANDOFF.md 伴随登记①)。
- 消歧后单题点测 3/3(loose/strict/recall 全过,deepseek-chat via muniu,兼为 12-23
  模型切换后 deepseek 出口首次单题真链路验证)。
- evals README 增 2026-12-28 注记(消歧依据/点测结果/换指纹提示/裁决指针)。

## Capabilities

无(评测资产修正,不涉能力规格)。

## Impact

- 代码:`apps/api/evals/olist.yaml`(1 题问句)、`apps/api/evals/README.md`(注记)、
  `docs/HANDOFF.md`(T5.2 裁决落档)。
- 行为变化:仅评测资产;线上链路零改动。

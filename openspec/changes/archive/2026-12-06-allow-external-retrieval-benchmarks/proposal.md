# 允许外部检索基准接入评测

## Why

检索评测器把「自建题集必须覆盖三类跳型」与「评测运行必须覆盖三类」混为一谈,
并且禁止新增数据源登记。公开多跳基准(HotpotQA、2WikiMultihopQA、MuSiQue、
MultiHop-RAG)的 gold 天然分布在 ≥2 份文档,可用题全部是跨文档多跳;它们既过不了
跳型自检,也没有隔离语料的数据源可放。要接入只能靠全局环境变量开关或伪造单跳/
同文档多跳题——两者都是掩盖设计问题的补丁。

## What Changes

- 题集用声明字段表达期望:`expect_categories`(缺省三类跳型)、
  `min_macro_recall`(缺省 0.5,实现层坏档闸),自检按声明校验。
- gold 片段唯一性在运行时强制:命中多个父块的片段判评测集非法,不再静默取首个
  (既有单测口径本就要求唯一,运行时实现与文档意图不一致)。
- 外部基准语料 SHALL 使用专用数据源承载,与既有评测语料隔离。
- 评测集自检抽为纯函数模块,harness 与默认门禁单测共用同一份判定。

## Capabilities

- retrieval-eval: MODIFIED(检索评测运行形态、检索评测集结构)

## Impact

- 现有题集零行为变化:缺省声明即现状(三类跳型、题量/多跳下限、0.5 坏档闸)。
- 新增 `apps/api/evals/retrieval_dataset.py`;`evals/retrieval_metrics.py` 的片段
  映射由「取首个命中」改为「唯一命中否则非法」。
- 外部语料与题集不入库,只入库转换脚本
  (`evals/retrieval/prepare_multihop_rag.py`),评测时用 `KM_EVAL_RETRIEVAL_DATASET`
  指向仓库外的 yaml 绝对路径。

## Non-goals

- 不改指标定义、不改既有题集内容、不改检索实现。
- 不新增环境变量开关;不合成单跳/同文档多跳题去凑跳型。
- 不引入 C-MTEB 等需要子采样语料的基准(与公开数字不可比,本轮不接入)。

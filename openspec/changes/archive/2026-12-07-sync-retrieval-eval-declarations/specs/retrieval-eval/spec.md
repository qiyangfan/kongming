## MODIFIED Requirements

### Requirement: 检索评测集结构

评测集 SHALL 为文件态:语料 Markdown 文档集 + 问题集(每题含 id/question/
category/gold)。gold SHALL 以「文档名 + 必含文本片段集」表达,运行时由分块
纯函数确定性映射到 gold 父块集合,SHALL NOT 硬编码块标识;片段 SHALL 唯一落入
一个父块,零命中或多命中的片段 SHALL 判评测集非法。category SHALL 覆盖题集
声明的跳型集合(缺省为单跳、同文档多跳、跨文档多跳三类);多跳题的 gold SHALL
映射到不少于两个父块。种子语料 SHALL 包含跨文档关联事实(证据分布于不同文档),
题量与跳型分布 SHALL 满足题集声明的下限(总题数与多跳题数下限进评测集自检)。
题集 SHALL 可声明检索窗口 `top_k`(缺省 5,取值须落在试跑端点支持的 1–20)与
坏档闸下限 `min_macro_recall`(缺省 0.5,取值 0–1);声明值 SHALL 在装载时校验,
类型或范围非法 SHALL 判评测集非法,SHALL NOT 落到试跑阶段才失败。

#### Scenario: 题目结构与跳型覆盖

- **GIVEN** 检索评测集文件
- **THEN** 每题含 id/question/category/gold,category 覆盖题集声明的跳型集合(缺省三类)
- **AND** 多跳题 gold 映射到 ≥2 个父块,跨文档多跳题的 gold 父块分布于 ≥2 份文档

#### Scenario: 外部基准声明跳型子集

- **GIVEN** 外部基准题集只覆盖跨文档多跳
- **WHEN** 题集声明其跳型集合
- **THEN** 自检按声明校验,不再要求三类齐全

#### Scenario: 片段命中多个父块时判非法

- **GIVEN** 某 gold 片段同时落入同一文档的两个父块
- **WHEN** 评测计算 gold 父块映射
- **THEN** 映射失败并拒绝启动,SHALL NOT 静默取任一父块

#### Scenario: 语料重切后 gold 映射稳定

- **GIVEN** 语料被重新上传触发重切
- **WHEN** 评测计算 gold 父块映射
- **THEN** 同一文本片段映射到包含它的父块,映射不依赖块序号或块标识

#### Scenario: 评测集自检下限

- **GIVEN** 评测集装载
- **WHEN** 自检执行
- **THEN** 总题数与多跳题数低于题集声明下限时评测启动失败(防小样本虚高)

#### Scenario: 声明检索窗口与坏档闸下限

- **GIVEN** 题集声明 `top_k` 与 `min_macro_recall`
- **WHEN** 评测集装载
- **THEN** 取值范围非法(窗口越出 1–20、下限越出 0–1)时拒绝启动
- **AND** 未声明时按缺省值(5 / 0.5)执行,既有题集行为不变

### Requirement: Recall@k 指标与基线红线

指标 SHALL 为纯函数:父块级 Recall@k(k 由题集声明的检索窗口给定,缺省 5)与
全跳覆盖率(gold 父块全部进入 top-k 的题占比),输出逐题明细与分类聚合。指标
纯函数 SHALL 由默认测试门禁单测守护(不依赖评估环境)。基线 SHALL 记录进评测
README 基线表(标注原因,含所用 k);回归红线 SHALL 为宏观 Recall@k(题集声明的
k,缺省 5)劣化 ≥5pp 判失败,劣化超预期逐题溯源(与 eval 域基线口径一致)。

#### Scenario: 指标计算

- GIVEN 某题 gold 父块集合与试跑返回的 top-k 父块名次
- WHEN 指标计算
- THEN Recall@k = gold 命中数 / gold 总数,全跳覆盖率 = 全部 gold 命中记 1 否则记 0

#### Scenario: 指标纯函数默认门禁守护

- GIVEN 指标为纯函数
- WHEN 常规测试门禁运行(无评估环境)
- THEN 指标单测执行,判定回归即时暴露

#### Scenario: 回归红线

- GIVEN 新基线与前基线并列
- WHEN 宏观 Recall@k(题集声明的 k)劣化 ≥5pp
- THEN 判失败并逐题溯源(区分评测集改动影响与检索行为变化)

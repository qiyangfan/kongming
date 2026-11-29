# Spec Delta(eval)

## ADDED Requirements

### Requirement: 评估延迟与成本采集

评估运行 SHALL 逐题记录题级墙钟延迟(单调时钟),并经响应携带的 trace 标识
聚合该题链路内全部 LLM 用量(调用次数、输入/输出 token、链路内 LLM 耗时
合计)。统计输出 SHALL 在既有分数之外包含:题级墙钟延迟 P50/P95、token
总量(输入/输出分列)、估算总成本与每题平均成本、成本不可得题数。成本
SHALL 由随代码入库的模型单价表计算(单价条目 SHALL 注明来源与生效日期,
价格变更 SHALL NOT 回改历史记录);单价表未收录的模型 SHALL 计入「成本
不可得」并显式呈现,SHALL NOT 静默记零。延迟与成本 SHALL 以信息面呈现,
与基线的对照 SHALL 受跨指纹可比性标注约束;延迟与成本 SHALL NOT 作为回归
红线(红线仍为黄金指标劣化 ≥5pp)。

#### Scenario: 统计块含延迟与成本

- **GIVEN** full 层评估运行完成,全部题目单价可得
- **WHEN** 统计块输出
- **THEN** 分数行之外含墙钟 P50/P95、token 入/出、估算总成本、每题平均成本
- **AND** 逐题明细可对应到墙钟延迟与该题用量

#### Scenario: 未知模型成本不可得

- **GIVEN** 链路使用了单价表未收录的模型
- **WHEN** 统计块输出
- **THEN** 该题成本不计入金额合计,计入「成本不可得」题数并显式呈现
- **AND** SHALL NOT 以 0 元参与均值

#### Scenario: 跨指纹不可比标注覆盖延迟成本

- **GIVEN** 本次运行指纹与基线指纹不同
- **WHEN** 输出延迟/成本对照
- **THEN** 与分数同样标注不可比,SHALL NOT 解读为回归或改善

#### Scenario: 延迟成本不设红线

- **GIVEN** 本次运行延迟 P95 较基线大幅上升、分数持平
- **WHEN** 门禁判定
- **THEN** 结果不因延迟判失败;劣化信息以对照数据呈现供溯源

### Requirement: 评审抽检自身开销

judge 抽检运行 SHALL 记录评审调用次数;评审客户端回传用量时 SHALL 记录
token 与按单价表估算的成本,不回传时 SHALL 显式标注口径(仅次数与墙钟)。
评审自身开销 SHALL 随运行结果一同呈现,SHALL NOT 静默不计。

#### Scenario: 评审开销入统计

- **GIVEN** smoke 层 judge 抽检运行完成
- **WHEN** judge 段输出
- **THEN** 含评审调用次数;客户端回传用量时另含 token 与估算成本

#### Scenario: 用量不可得口径标注

- **GIVEN** 评审客户端不回传用量
- **WHEN** judge 段输出
- **THEN** 仅呈现次数与墙钟,并显式标注「用量不可得」口径

# Tasks: add-eval-latency-cost

## 1. 采集与聚合

- [x] 1.1 先写失败测试:runtime_metrics 纯函数——按 trace 聚合 usage 行
      (次数/token 入出/LLM 耗时合计)、P50/P95 计算(含偶数样本插值口径)、
      未知模型计数
- [x] 1.2 实现 `evals/runtime_metrics.py`:单调时钟计时封装、响应 trace 标识
      捕获、经 `KM_EVAL_PG_DSN` 按 trace 查询聚合;测试进 `tests/`
      (默认门禁,evals 惯例)
- [x] 1.3 test_eval.py/conftest.py 接线:逐题采集落内存结构,失败题也如实
      计入延迟(用量可能残缺,聚合容错)

## 2. 单价表与成本

- [x] 2.1 `evals/model_prices.json` 首版:从 sys_llm_usage DISTINCT model 取
      现网在用模型清单,逐条填单价+币种+来源+生效日期;加载器(缺条目返回
      None 不抛错)+ 单测
- [x] 2.2 成本计算:token×单价(入/出分开),总成本/每题均值/成本不可得
      题数;单测覆盖未知模型不进均值

## 3. 呈现与基线

- [x] 3.1 统计块扩展:full 统计行增延迟 P50/P95(墙钟+链路 LLM 合计双口径)、
      token 入/出、估算总成本、每题均值、成本不可得数;跨指纹不可比标注
      覆盖延迟/成本行(复用 073 机制);输出格式化纯函数+单测
- [x] 3.2 基线文件升级:JSON 读写(指纹+P95+每题成本+时间),旧裸格式按
      无基线处理并提示迁移;`KM_EVAL_BASELINE_FINGERPRINT` 语义不变;单测
- [x] 3.3 judge 段:核实评审客户端 usage 回传能力,按 D5 两形态之一实现
      (次数必记,token/成本可得则记);随 run 结果呈现;单测

## 4. 运行验证与文档

- [x] 4.1 smoke 实跑一次:核对统计块新字段形态、JSON 基线文件生成、
      成本不可得路径(临时改错一个模型名验证)
- [x] 4.2 README 注记:基线表新行「延迟 P95 / 成本」列约定、单价表核对
      节律、双延迟口径解释
- [x] 4.3 `make check` 全套(tests/ 新增单测进默认门禁确认;api-check 1971 passed)

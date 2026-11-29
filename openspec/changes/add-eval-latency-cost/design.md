# Design

## Context

现状:评估器以进程外 pytest 工具形态跑真实链路(`/chat/query`,
persist=false);`conftest.py` 用 httpx 调端点,未读响应头、未计时;
`sys_llm_usage` 已按 trace 记录每次 LLM 调用(token 三列/latency_ms/model/
task/status);评估已有 gold 直连 PG 连接(`KM_EVAL_PG_DSN`)可复用;
基线纪律=README 表 + 本地 `.baseline_fingerprint`(裸指纹文本)+
`KM_EVAL_BASELINE_FINGERPRINT` CI 注入;judge 抽检经独立 LLM 客户端
(KM_EVAL_LLM_API_KEY),用量是否回传待实现期核实。

## Goals / Non-Goals

**Goals:**

- 一次 full/smoke 运行即可读到:质量分数 + 延迟分位 + token + 估算成本,
  无需事后手工翻库。
- 单价表随代码演进、有据可查;未知模型不污染成本数字。
- 与既有基线/指纹/红线机制完全正交(红线零变化)。

**Non-Goals:**

- 延迟/成本软阈值门禁、流式首字指标、外部平台对接(见 proposal Non-goals)。

## Decisions

### D1 取数路径:评估侧 PG 直连聚合,不走 admin API

复用 `KM_EVAL_PG_DSN`(gold 执行已在用)按 trace_id 查 `sys_llm_usage`;
admin 端点需鉴权与分页语义,评估场景只读聚合,直连最短。批量形态:逐题
`WHERE trace_id = :tid` 一查(题量 <100,无性能问题),不引入批量缓存复杂度。

### D2 双延迟口径:墙钟与链路 LLM 耗时并列,语义分开呈现

墙钟(单调时钟,含链路全部环节)=用户体验口径;链路内 LLM 耗时合计
(usage 表 latency_ms 求和,仅成功行)=模型侧口径。两者差异=编排/检索/执行
开销,并列输出才能定位「慢在模型还是慢在链路」。分位数取 P50/P95(题量
smoke≈5 时 P95=最慢题,如实呈现不回避);平均 SHALL NOT 作为呈现口径
(业界共识:均值藏长尾)。

### D3 单价表:`evals/model_prices.json` + 加载器,JSON 不用 py

数据(会频繁改价)不进代码;条目
`{model: {input_per_1m, output_per_1m, currency, source, effective_date}}`,
模型名精确匹配(运行时 usage 行的 model 原值)。加载器缺条目返回 None 并
由统计层计数,SHALL NOT 抛错中断跑分。备注字段登记协议口径(如网关倍率)
供人工核对。

### D4 基线文件升级为 JSON,旧格式单向迁移

`.baseline_fingerprint` 新格式
`{"fingerprint": "...", "latency_p95_ms": ..., "cost_per_case": ...,
"recorded_at": "..."}`;读到旧裸文本格式 → 视为无基线并打印迁移提示,
SHALL NOT 猜测解析。`KM_EVAL_BASELINE_FINGERPRINT`(CI 注入)语义不变,
仍只比对指纹;nightly artifacts 增延迟/成本 JSON 输出,供跨次人工对照
(自动对照=后续软阈值变更的范围)。

### D5 judge 开销:能力探测,不阻塞

实现期核实 judge 客户端响应是否携带 usage;携带则记 token+成本(同一
单价表),不携带则记调用次数+墙钟并标注口径。两种形态都不阻断评审主流程
(评审失败已有独立收敛)。

## Risks / Trade-offs

- [usage 行与题目错配(重试/共享 trace)] → trace 是每题新值(ensure_trace_id
  每请求生成),错配面仅限评估器自身重试逻辑(现无);聚合按 trace 精确匹配,
  残留风险登记。
- [单价过期失真] → source+effective_date 字段强制留痕;README 注明核对节律
  (随基线重跑顺手核对)。
- [smoke 层 P95 无统计意义] → 如实输出(smoke 即全量最值),full 层才具
  分位意义;呈现层不伪装。

## Migration Plan

无迁移。新格式基线文件在首次运行后自然生成;单价表首版收录现网在用模型
(实现期从 sys_llm_usage DISTINCT model 取清单)。回滚:统计块回到纯分数
形态即现状,采集代码路径无副作用。

## Open Questions

- judge 客户端 usage 回传能力(实现期核实,spec 已按两种形态都立规,无歧义)。

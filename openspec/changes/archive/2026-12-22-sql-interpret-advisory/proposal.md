# Proposal

## Why

连弩 3.0.0 的理解面(语句级语义解释 `interpret`,契约 interpretation/1;规范化审核
`advisory`,advisory/1,217 条规则三档)引擎侧就绪,孔明零承接:审计里一条被拦的
SQL 只有 reason 码,管理员回答不了「这条 SQL 到底想干什么、写得有没有问题」。interpret
在 Python 门面已暴露(`Engine.interpret`,入参 policy + 可选 catalog),零上游依赖即可接;
advisory 仅绑定面(无 CLI 子命令),PyO3 绑定未暴露,需先补绑定。审计行已具备全部
输入(sql_text 原文、datasource_key、verdict、duration_ms),按需计算即可,无需落库。

前置事实(调研结论):
- interpret = analyze + interpret 一次拿全:结论/语义/画像(复杂度评分、档位、指标)/
  血缘四块;JSON 形态只含编号、参数与结构化数据,不含自然语言——孔明侧渲染自由。
- advisory 是七类规则包(DDL/MIG/PERF/STY/ANA/SEM 等)之上的统一信封,审核项
  **永不改变安全判定结论**(连弩规格明约);部分规则(ANA/SEM 角色与存在性类)
  依赖目录,无目录时如实跳过不误报。
- interpret 已暴露但 advisory 未暴露:PyO3 与门面需补 advisory 方法(镜像 interpret
  模式,纯加法)。

## What Changes

- 上游连弩仓:PyO3 绑定与 Python 门面补 advisory 入口(Rust advisory 实现已存在;
  与列级绑定补丁同批发布,孔明升 pin 待发布授权)。
- 孔明 api 审计理解面:审计行详情新增按需计算的两个只读视图——
  - SQL 解释:以防火墙策略 + 该行数据源目录(列级策略域已建时;未建则以无目录
    计算,依赖目录的检查如实缺席)生成 interpretation/1 报告;
  - 审核发现:advisory/1 报告(严重/警告/提示三档,含位置与建议标识)。
  两者均不落库、不改该行 verdict、不产生任何 SQL 执行。
- 管理台:审计详情新增「SQL 解释」与「审核发现」两个面板(JSON 由孔明前端渲染,
  编号与判定报告、语义问题一一对应)。
- 契约管线:新端点进 OpenAPI,`contracts/openapi.json` 同步提交(ADR-005)。

## Capabilities

### New Capabilities

- `sql-understanding`:SQL 解释与审核承接域——审计行的语义解释报告与规范化审核
  发现的按需计算契约、结果形态与管理台呈现。

### Modified Capabilities

(无既有 requirement 行为变化;审计查询接口不动,新增的是审计行之上的只读理解端点。)

## Impact

- `apps/api/kongming/audit/`(或新域包)新增理解端点;`apps/admin/` 审计详情扩展;
  `contracts/openapi.json`。
- 上游 `/Users/solvela/workspace/longzhong/liannu`:crates/liannu-python、python 门面。
- 信任边界不变:引擎 api 进程内纯计算,agent 面零改动(ADR-002/ADR-017)。

## Non-goals

- 不把 advisory 接入 agent 生成链或 scorer:审核项永不改变判定,生成侧接入是另一
  个有行为后果的决策(延迟预算、判分口径),另行评估。
- 不给 eval 题集加结构审核门禁(gold SQL 零严重审核项之类):advisory 在真实 SQL
  上的误报分布未经观察,先上 gold 门禁会造成题集返工;评测承接登记为后续候选。
- 不落库缓存解释/审核结果:审计行不可变,按需确定性计算,缓存收益不抵复杂度。
- 不接 profile/lineage 独立绑定与 workload 负载分析(workload 另行立项;画像数据
  已由 interpret 画像块承载)。
- 不做 SQL 优化建议执行(autofix 补丁应用):审核发现只读呈现。

# Proposal

## Why

连弩 3.0.0 已在孔明双面切主(2026-12-22-integrate-liannu-3-primary),但列级权限与脱敏
(column_rules/release/catalog,连弩 006 迁移)只有引擎能力,孔明侧零承接面:无列标签与
列规则的存储模型、无目录文档构建、执行管线不消费列级策略、管理台无配置入口、eval 层
无用例。数据问答平台对「敏感列不能看/只能看打码值」是企业场景的硬需求,引擎侧能力
已就绪且 fail-closed(CATALOG_REQUIRED),接入后孔明的防线从「行级 data_scope」扩展到
「行 + 列」两级。

前置事实(调研结论):
- 连弩 Rust API 已有 `Engine::guard_with_catalog` / `Engine::release_with_catalog`,但
  PyO3 绑定与 Python 门面未暴露(仅 check/guard/interpret/workload/explain 五入口),
  列级放行必须先补绑定。
- 策略文档 column_rules 段与目录 JSON 文档均可由调用方构造(Policy 构造即校验;
  interpret 的 catalog 参数已走同一条 serde 归一路),孔明侧可自建目录文档,无需
  连弩提供目录构建绑定。
- 引擎产物自检(再判定 PASS 才交出)与 13 方言脱敏形态登记(纯函数断言)由连弩
  规格与冻结语料保证;PG 是认证档。

## What Changes

- 上游连弩仓:PyO3 绑定与 Python 门面补 `guard_with_catalog` / `release_with_catalog`
  两个方法(镜像 interpret 的 catalog 归一模式;Rust 侧实现已存在,绑定层纯加法)。
  发布随连弩发布授权流程(可与待发布 3.0.1 同批或次版本),孔明升 pin 待发布后进行。
- 孔明 api 新增列级策略域:列标签存储(数据源 × schema × 表 × 列,管理员手标)、
  列规则存储(规则文档 JSON,写入时经引擎 Policy 构造校验 fail-closed;动作
  拒绝/脱敏/不返回;限额 max_complexity / max_in_values)。
- 目录文档构建服务:按数据源只读内省;列、类型、可空与主键从 information_schema 读取,
  外键通过 semantic/introspection.py 按 PostgreSQL 约束表 OID 配对,避免不同表的同名外键互相混淆。
  标签存储合成连弩目录 JSON,schema/表/列三级完整性标记如实落「不完整」;按数据源缓存,
  标签/规则/数据源变更定向失效。
- 执行管线接入列级防线:配置了列规则的数据源,行级过滤与列级规则经引擎
  guard_with_catalog 一并注入(无行级过滤的系统调用走 release_with_catalog),
  引擎产物即最终执行 SQL(plan/1 参数按名绑定,AppliedSQL.params 形态兼容);
  引擎拒绝(COLUMN_DENIED / LIMIT_NOT_ENFORCED / CATALOG_REQUIRED)fail-closed
  落审计 BLOCKED/ERROR;改写产物复检三件套保留;未配置列规则的数据源管线逐字节不变。
- 管理台:数据源详情新增列标签与列规则管理(增删改查、启停)。
- eval 层承接:新增列级策略评测题集(eval 租户预置标签与规则,断言脱敏产物、
  拒绝与不返回行为),纳入既有评测门禁。

## Capabilities

### New Capabilities

- `column-policy`:列级权限与脱敏承接域——列标签与列规则的存储契约、目录文档构建、
  列级策略管理 UI 与评测承接。

### Modified Capabilities

- `sql-execution`:执行防线新增「列级权限与脱敏防线」要求(引擎产物接管条件、
  fail-closed 判定码、系统调用仍受列级约束、未配置数据源不变)。

## Impact

- `apps/api/kongming/`(新域包 column_policy 或归 datasource 域扩展)、`internal/`
  执行管线、Alembic 新迁移(标签/规则两表,ADR-004:UUID v7 主键、状态列
  VARCHAR+CHECK、timestamptz)。
- 管理端点与契约:`contracts/openapi.json` 同步提交(ADR-005);admin SPA 数据源页扩展。
- 上游 `/Users/solvela/workspace/longzhong/liannu`:crates/liannu-python、python 门面
  (独立仓库变更,不经本仓门禁)。
- 信任边界不变:引擎仍是 api 进程内纯计算,目录构建由持凭证的 api 侧完成,
  agent 面零改动(ADR-002/ADR-017 定位不变)。

## Non-goals

- 不改行级 data_scope 产线契约:未配置列规则的数据源,引擎仍仅作前置闸,产物由
  内置 SQLGlot 改写器生成,`km_ds_N` 参数契约与逐字节一致测试保留。
- 不做列标签自动推断(按列名/类型猜敏感标签):标签一律管理员手工标注;铁律
  「通用问数不预设租户数据」禁止按字段名特判。
- 不开放非 PG 方言:内省与脱敏形态按 PG 认证档收口,多方言是未来假设(ADR-001)。
- 不接 advisory/interpret/workload 理解面(另行立项)与 selfheal findings 喂回
  (评估后暂缓,维持)。
- 不在本变更内发布连弩新版本或升 pin:对外发布按连弩仓发布授权流程,须 owner
  逐次授权;发布前本变更的引擎侧验证以绑定补丁的本地构建 + 真引擎契约测试承载。
- 不做敏感数据扫描/发现(DLP 式全库扫列内容):本变更只管「策略已声明列」的执行防线。

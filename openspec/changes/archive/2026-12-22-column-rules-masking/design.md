# Design

## Context

执行管线现状(`apps/api/kongming/internal/service.py::_apply_defenses`):数据源解析 →
防火墙初检 → data_scope 改写(引擎 guard 仅作前置闸,产物由内置改写器生成,
`AppliedSQL.params` 按名绑定)→ 复检三件套。策略单源在 `kongming/sqlfw/liannu_policy.py`
(防火墙/保留对象/schema 三份文档)。数据源域(`kongming/datasource/`)持连接信息,
default 路径走租户 schema(`tenant_<key>`),动态源走 `default_schema`(+public)。
列级防线需要的新输入是目录文档与列规则策略;内省已有先例(`kongming/semantic/introspection.py` 的外键内省):列、类型、可空与主键
只读查询 `information_schema`;外键用 `pg_constraint` 表 OID 配对,避免不同表的
同名外键互相混淆。

连弩侧:Rust `Engine::guard_with_catalog(sql, policy, filter, catalog)` /
`Engine::release_with_catalog(sql, policy, catalog)` 已存在;PyO3
(`crates/liannu-python/src/lib.rs`)只暴露 check/interpret/workload/explain/guard,
catalog 参数归一已有现成模式(`catalog_from_py`:dict/JSON → serde)。

## Goals / Non-Goals

**Goals:**
- 列规则数据源的执行产物由引擎生成(行+列一并注入),未配置数据源逐字节不变
- 标签/规则存储、目录构建、管理 UI、eval 夹具全部落地,形成可演示闭环
- 引擎校验即存储校验:非法规则进不了库,策略无平行拷贝

**Non-Goals:**
见 proposal Non-goals(行级产线契约、标签自动推断、非 PG 方言、连弩发布等)。

## Decisions

### D1 存储模型:两表 + 规则文档 JSONB

- `sys_datasource_column_tag`:tenant_id / datasource_key / schema_name / table_name /
  column_name / tags(text[]),四元组唯一;标签词非空约束。
- `sys_datasource_column_rule`:tenant_id / datasource_key / name / rule_doc(JSONB,
  连弩策略列级段形态)/ max_complexity / max_in_values(可空正整数)/ status(ACTIVE/DISABLED,CHECK)/ 时间戳。
- 规则校验用引擎 `Policy` 构造(fail-closed):规则文档即引擎策略片段,生效规则集
  合成策略文档时零转译——单一权威源(sql-execution spec「清单单一权威源」同款纪律)。
- 备选:结构化列存储(选择器/动作各一列)——查询友好但与引擎契约形状漂移,
  需要双向转译与一致性测试,否;schema 约束按 ADR-004(UUID v7/状态列 VARCHAR+CHECK/
  timestamptz)。

### D2 目录构建:api 侧合成目录 JSON,不用连弩目录构建绑定

- 数据源:列、类型、可空与主键从 `information_schema` 只读内省;外键通过
  `semantic/introspection.py` 按 `pg_constraint` 的表 OID 配对,避免不同表同名外键
  交叉匹配。schema 集与执行路径一致(default:租户 schema;动态源:default_schema + public)
  ——目录视角与防线视角同源。
- 完整性:本次内省覆盖到的 schema/表标完整;内省查询返回的列清单标完整;
  内省异常或超时的对象标不完整(fail-closed 而非报错阻断)。
- 标签并入:标签存储按数据源批量读出后并入目录列定义。
- 缓存:进程内按(tenant_id,datasource_key)缓存目录文档;default 的 schema 随租户变化,
  只按 datasource_key 缓存会串用租户目录。标签/规则写路径与数据源变更
  (`evict_engine` 调用点)定向失效,TTL 为 60 秒以覆盖其他进程的缓存。
- 备选:连弩 `catalog build`(DDL 输入)——需先拼 DDL 且不经引擎绑定,多一道
  无收益的序列化;`Engine.interpret` 的 `catalog_from_py` 已证明 catalog JSON 直接
  构造可行。

### D3 执行管线接入点:列规则数据源切换到引擎产物线

- 生效规则集为空 → 既有路径原样(内置改写器产物,逐字节不变)。
- 生效规则集非空:
  - 有行级过滤:`guard_with_catalog(sql, policy(列级段+既有防火墙段), filter_spec, catalog)`,
    filter_spec 沿用 `_filter_spec` 映射;产物 SQL + `params`(ds_0..ds_N,值由调用方
    按名绑定)进 `AppliedSQL.params`。
  - 无行级过滤(系统调用):`release_with_catalog(sql, policy, catalog)`。
  - 引擎拒绝(COLUMN_DENIED/LIMIT_NOT_ENFORCED)→ BLOCKED,
    CATALOG_REQUIRED → ERROR,落审计;绑定或引擎异常 → ERROR 留痕。
- 引擎产物仍过复检三件套(防火墙 + 保留表 + schema 边界)——纵深防御不因产物来源
  变化而降级;脱敏函数为方言登记纯函数,预期全绿(测试锁定)。
- 策略文档合成:列规则段 + 既有防火墙段同一份文档,保留对象/schema 段不并入
  (保留对象判定已有专门通道,复检兜底)。

### D4 上游绑定补丁形态

- PyO3 补 `guard_with_catalog` / `release_with_catalog` 两方法,镜像 interpret 的
  catalog 归一(`catalog_from_py`)与 `py.detach` 模式;门面薄包装 + 类型标注。
- 发布:随连弩发布授权流程(可与 3.0.1 门面修复同批);孔明在发布前用
  `uv pip install --path <本地构建>` 的真引擎契约测试验证,升 pin 待授权。

### D5 eval 夹具:独立数据源键 + 题集内规则声明

- 列规则评测用独立 datasource_key(不复用既有题集数据源),夹具(标签/规则)由
  题集声明、运行前注入、运行后清理,避免污染 sakila/olist 既有题集。
- 断言口径:脱敏题断言返回值形态(打码、列名不变),拒绝题断言 BLOCKED+码,
  不返回题断言列缺失;沿用 Execution Match 之外的专用断言形态(题集内声明)。

## Risks / Trade-offs

- 引擎产物接管列规则数据源的 SQL 形态:产物再判定 PASS 由引擎自检保证,
  复检三件套兜底;风险集中在产物与租户 search_path 的交互(限定名引号形态),
  契约测试以真实引擎 + 冻结语料形态覆盖。
- 目录内省开销:按数据源缓存 + 定向失效后,执行路径只在缓存 miss 时内省一次;
  `information_schema` 与 `pg_catalog` 查询和既有 datascope 列探测同量级。
- 3.0.0 门面缺陷(计划经异常携带)尚未随 3.0.1 发布:绑定补丁基于缺陷修复后的
  门面实现,孔明升 pin 前以本地构建验证;两缺陷兼容分支(apply_filter)不受影响。
- 标签维护成本:标签是手工人肉标注,初期覆盖率低=防线覆盖低;接受(防线语义
  fail-closed,未标注列不受约束),不做自动推断(见 Non-goals)。

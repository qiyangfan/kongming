# ADR-017: Liannu Rust 核心与 Python 调用面

日期: 2026-12-12
状态: 已接受

## 背景

liannu(packages/liannu)是 Kongming 的 SQL 安全引擎:防火墙三闸判定、schema
作用域、保留表拒读、行级改写,单遍解析产出全部结构。现为纯 Python,解析靠
sqlglot。执行链路上每条经 agent validate 与 api sqlfw 的 SQL 都要过它;引擎
判定是安全资产,要求行为绝对确定。

本机实测基线(Python 3.13 / sqlglot 30.x,冻结基线 121 用例 + 14 次改写,
热身后取 3 轮最优):判定 **143µs/语句**、行级改写 **111µs/次**。判定深度门
的兜底机制依赖 Python 运行时爆栈(RecursionError 捕获转受控拒绝,实测
表达式嵌套约 44 层临界),属"运行时不可控行为转受控"的补丁形态。

仓库已为引擎可替换性预置了完整的灰度设施:消费方(api sqlfw / agent
sqlguard)均为"内置权威路径(sqlglot)+ 引擎路径(liannu)"双轨,带
builtin/shadow/primary 三模式、启动自检、清单一致性校验、失败降级,以及
冻结对拍 fixture(121 用例)回放门禁——引擎整体可换而不动判定语义。

## 决策

liannu 的核心计算(深度预扫描、SQL 解析、防火墙三闸、schema 作用域、保留表、
行级改写)以 Rust 重写,经 maturin + PyO3 编译为 Python 原生扩展;Python 包
保留为薄门面,公开 API(`parse` / `GuardArtifact` / `self_check` / 常量清单)
签名不变。解析器换用 **sqlparser-rs(Postgres 方言)**。

要点:

1. **解析器选型 sqlparser-rs**:行级改写需要「AST 改写 → SQL 文本反渲染」,
   sqlparser-rs 是 Rust 生态同时具备解析、AST 操作与反渲染的库(libpg_query
   只有解析,无反渲染能力)。
2. **清单唯一定义处不动**:保留表/前缀/保留 schema/危险函数仍在
   `liannu.rules`(Python)定义,门面每次调用注入原生侧;Rust 不持有字面值,
   消费方的恒等断言守护不受影响。`READONLY_ROOTS` 保持 sqlglot 类元组——
   它是消费方内置路径 isinstance 的概念,不属引擎。
3. **消费方适配仅一处**:agent `sqlguard._from_artifact` 不再对
   `artifact.statements` 做 sqlglot isinstance(引擎产物不再暴露 sqlglot
   AST),改用门面提供的根语句访问器;api 侧零改动。
4. **版本 0.2.0**,两消费方 `==` pin 同步;包定位「纯进程内计算、零 IO」不变。

### 已知行为差异(显式登记,非缺陷)

1. **PARSE_ERROR 明细文本随解析器变化**:报错文本是解析器实现细节,判定
   分类前缀(`PARSE_ERROR:`)与拦截方向不变。基线回放对此类期望放宽为前缀
   比对;shadow 对拍在语法非法输入上属已知差异类,内置权威判定不受影响。
2. **深度兜底机制现代化**:Rust 解析无爆栈形态,parse 期兜底从
   RecursionError 捕获改为显式 AST 深度上限,超限同样收敛为
   `DEPTH_EXCEEDED` 受控拒绝;括号深度预扫描语义逐字保留。
3. **解析能力边界**:sqlparser-rs 不能解析而 sqlglot 能解析的形态按
   `PARSE_ERROR` 拒绝(fail-closed,方向安全)。
4. **双引擎对抗评审登记(2026-12-12)**:
   - 嵌套写/SELECT INTO/CTE 遮蔽曾存在全树遍历盲区(派生表/表达式子查询
     位置漏检,方向翻转向 fail-open),已修复为结构下钻 + 表达式子查询
     全收集,对抗语料沉淀为回归测试(见 test_rules.py);
   - `SELECT 1; -- ;\nSELECT 2`:内置路径因 sqlglot 把注释后语句解析成
     Semicolon 伪节点而拦截,引擎按真实语义放行(两条均为只读)——属
     内置解析瑕疵类,引擎行为更正确,不追随;
   - 行级改写非冻结形态的渲染归一差异:函数名大小写(`count` vs `COUNT`)、
     布尔字面量、别名列清单空格——SQL 语义等价,仅文本形态不同,登记不追;
   - 表函数主表的行级改写:内置会注入谓词(产物为坏 SQL),引擎原样返回
     (保守方向),消费链路经 main_table_ref 探测后不可达该分支;
   - 公开参数边界:`dialect` 仅支持 postgres(其他值显式 ValueError),
     `max_depth` 负数按受控拒绝、超大值等价不设限(与旧版语义对齐)。

## 核心论据

1. **判定路径的类型/内存安全**:安全规则的确定性由静态类型承担;AST 遍历
   不再有解释器递归限制,深嵌套 DoS 防护从「运行时爆栈兜底」变「显式上限」。
2. **性能余量实测**:每语句判定 143µs → **8µs**(约 18 倍),行级改写
   111µs → **7µs**(约 16 倍)(同口径复测:冻结基线 121 用例 + 14 次改写,
   热身 1 轮后取 3 轮最优)。shadow 模式(默认)下管线总成本 = 内置权威 +
   引擎对拍,引擎对拍段成本下降一个数量级;且原生段释放 GIL,FastAPI/agent
   高并发下解析不再挤占事件循环。
3. **灰度设施零新建**:双轨 + shadow + 基线回放全部复用,迁移风险由既有
   门禁承载,不新增流程。

## 影响/成本

- **构建链**:liannu 构建后端 hatchling → maturin;开发环境需 Rust 工具链
  (cargo ≥1.85),CI 的 liannu-check 增加 cargo fmt/clippy/test,Docker
  构建期(api/agent 镜像)需装工具链。运行时零新增依赖(纯静态链接)。
- **测试资产**:Rust 侧单测覆盖解析与判定接线;Python 侧基线回放、规则、
  改写、深度测试全量保留为验收面;深度兜底测试的触发形态随机制更新。

## 已否决的替代方案

| 方案                          | 否决理由                                                                                                        |
| ----------------------------- | --------------------------------------------------------------------------------------------------------------- |
| 保持纯 Python                 | 判定是每请求热路径上的安全资产,静态类型与显式深度上限优于运行时爆栈兜底;shadow 双轨下解析成本翻倍的形态长期存续 |
| pg_query(libpg_query 绑定)    | 无 AST→SQL 反渲染,行级改写产物无法生成 SQL 文本,直接不可行                                                      |
| Rust 独立进程 / sidecar       | 违反「纯进程内计算、零 IO」包定位;引入进程间通信新故障面                                                        |
| Python 手写解析器替代 sqlglot | 语言税照付且解析器质量低于两个成熟实现,两头不占                                                                 |

## 诚实标注

- 动机排序:类型/内存安全与受控深度防护 > 性能余量。绝对收益以复测数字为准
  (基线 143µs/111µs,复测口径一致);若复测收益不显著,性能论据降权、
  安全与防护论据独立成立。
- liannu 仍保留 sqlglot 依赖(仅用于 READONLY_ROOTS 类元组与内置对拍语义),
  两消费方的内置权威路径继续直接依赖 sqlglot——「摆脱 sqlglot 供应链」
  不是本决策的效果,勿误记。
- 本决策是包级决策,不动摇 ADR-001 的语言定案(业务后端仍是 Python 双进程)。

## 修订记录

- **2026-12-14：接入 Liannu 2.0。** API 与 Agent 从 `parse()` / 解析产物迁移到
  可复用的 `Engine`、显式 `Policy` 与结构化报告；策略构造及报告映射由 Kongming
  适配层负责。Liannu 2.0 不再提供 `liannu.rules` 常量模块，Kongming 保留对象、
  schema 与危险函数清单集中在 API 的 `sqlfw/liannu_policy.py`。
- API 将 `USER_EQ` / `DEPT_IN` 映射为 `Engine.guard` 过滤规格。guard 负责检查
  过滤可安全应用；返回给执行层的 SQL 和 `km_ds_N` 绑定参数继续由既有 SQLGlot
  改写器生成，以保持当前 SQL 文本和参数名契约。Agent 通过 `Engine.check` 做
  只读根预检；两端仍保留 builtin / shadow / primary 与 SQLGlot 回退。
- 2026-12-15 起 `apps/api`、`apps/agent` 直接消费 PyPI 正式来源的 `liannu==2.0.0`
  （wheel 安装），本地工作区路径依赖已移除；独立 checkout 安装已验证（独立 clone
  后 `uv sync` 与契约测试通过）。仓库暂无应用级 Dockerfile，「容器构建」待容器化
  立项时以 PyPI 来源自然满足。
- 2026-12-30：API 与 Agent 升级到 PyPI `liannu==4.0.0`。4.0.0 保留 Kongming 使用的
  Python 接口：API 调用 `Engine.check`、`Engine.guard`、`Engine.interpret`、
  `Engine.workload` 与 `self_check`，Agent 调用 `Engine.check` 与 `self_check`；移除的
  `dialect_tier` 字段未被 Kongming 消费。继续保留双轨与内置回退；两个应用锁文件分别固定
  4.0.0，回退时将两个声明与锁文件一并恢复到 3.0.2。

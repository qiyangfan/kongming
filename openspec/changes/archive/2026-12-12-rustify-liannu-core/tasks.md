## 1. Rust 核心(packages/liannu)

- [x] 1.1 Cargo 工程就位:maturin 混合包,Cargo.lock 入库;`cargo fmt/clippy` 门禁基线干净。
- [x] 1.2 深度预扫描移植:引号/注释/Dollar 引用跳过与括号计数逐字同语义,Rust 单测对齐 test_depth 全部词法用例。
- [x] 1.3 解析与根分类:sqlparser-rs Postgres 方言多语句解析,语句根类型映射 sqlglot 词表(Select/Union/Subquery/Insert/…/TruncateTable),无法解析 → PARSE_ERROR(fail-closed)。
- [x] 1.4 三闸判定:防火墙(只读根/SELECT INTO/写节点/危险函数)、schema 作用域(引号折叠语义)、保留表(CTE 遮蔽/保留 schema),常量参数注入,Rust 单测对齐 test_rules 全部用例。
- [x] 1.5 行级改写:最外层 WHERE 注入 + 命名占位符 `:name` 反渲染,SKIP/UNSUPPORTED 原样返回,改写前深拷贝防叠写;表别名显式 `AS` 化对齐内置产物(基线冻结 14 次改写逐字节一致)。
- [x] 1.6 PyO3 门:清单经门面注入,GIL 释放(detach);self_check 冒烟路径与包顶层一致。

## 2. Python 门面与验收面(packages/liannu)

- [x] 2.1 GuardArtifact 门面:字段与方法签名不变,委托原生;新增根语句访问器 validate_roots/statement_count。
- [x] 2.2 基线回放适配:PARSE_ERROR 类期望放宽为前缀比对,121 用例 + 2 深度用例回放 0 不一致;表函数 main_table_ref('') 与三段式 schema 段对齐内置语义。
- [x] 2.3 深度兜底测试更新:触发形态从 RecursionError 改为 AST 深度上限 + 解析器递归上限归入 DEPTH_EXCEEDED,受控契约不变。
- [x] 2.4 版本 0.2.0:`make liannu-check` 全绿(cargo fmt/clippy/test + ruff/pylint/mypy/pyright/deptry/pytest--cov/lint-imports)。

## 3. 消费方与构建链

- [x] 3.1 agent `sqlguard._from_artifact` 改用 validate_roots;test_sqlguard_validate/single_source 23 项全绿。
- [x] 3.2 api/agent pyproject pin 0.2.0 + uv.lock 同步;test_sqlfw_engine/test_reserved_single_source 22 项全绿。
- [x] 3.3 Makefile `liannu-check` 并入 cargo fmt/clippy/test;CI liannu 作业加 cargo 三件套 + rust-cache;api/agent Dockerfile deps 阶段装工具链(cargo + build-essential,运行时镜像不带)。
- [x] 3.4 修复消费方 `_load_engine` 一次性加载缺陷(api+agent):加载成功存入 `_engine`,真实时序(先启动自检后服务)下影子对拍持续生效;测试先行(红→绿),计数断言改增量式(计数器进程级累计)。
- [x] 3.5 av 19.0.1 已撤回(内存破坏通告)→ uv constraint-dependencies 收口 ≥19.0.2,锁内实际解析 19.1.0。
- [x] 3.6 Rust 依赖审计门禁:deny.toml(advisories/bans/licenses/sources,许可清单=依赖树实际出现的许可),make liannu-check 与 CI liannu 作业接入 cargo-deny,四项全绿。

## 4. 验证与收口

- [x] 4.1 性能复测:基线同口径对比——判定 143µs → 8µs/语句(约 18 倍),改写 111µs → 7µs/次(约 16 倍);数字已回写 ADR-017。
- [x] 4.2 `make check` 相关子集全绿(liannu-check/api-check/agent-check);手测 shadow 模式对拍路径(启动自检 + 显式注入 + validate 流程,4/4 引擎与内置一致)。

## 5. 代码评审迭代循环(会话内独立评审 + 修复)

- [x] 5.1 独立深度评审:Rust 核心 + 门面对抗语料 64 例双引擎对拍、PG 18.6 实机执行验证、53 例词法逐字对拍、33 例 panic 模糊。
- [x] 5.2 P0 修复:嵌套写/SELECT INTO/CTE 遮蔽的全树遍历盲区(派生表/LATERAL/表达式子查询,43 处方向翻转)→ 结构下钻 + 表达式子查询克隆递归;括号包裹数据修改的根分类误放行;对抗语料 10 例沉淀为回归测试(红→绿)。
- [x] 5.3 P2 修复:双末尾分号收敛 EMPTY_STATEMENT;max_depth 负数/超大值边界对齐旧版语义;i64 域钳制;dialect 非 postgres 显式 ValueError;原生入口 panic 兜底转 ValueError(不再穿透消费方降级)。
- [x] 5.4 P1 卫生:.dockerignore 补 **/target/ 与 *.so(本地 Rust 产物不进构建上下文)。
- [x] 5.5 已知差异登记进 ADR-017:内置解析瑕疵类(分号后接注释)、渲染归一差异、表函数 apply 保守退化。

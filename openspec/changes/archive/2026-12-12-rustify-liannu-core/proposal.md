## Why

liannu 是执行链路每条 SQL 都要过的安全引擎,现为纯 Python(sqlglot 解析),
判定 143µs/语句、改写 111µs/次(基线实测);深度门的兜底依赖 Python 运行时
爆栈转受控拒绝。判定作为安全资产,解析与遍历应有静态类型与内存安全保证,
深嵌套防护应有显式上限而非运行时兜底。决策依据见 ADR-017。

## What Changes

- liannu 核心计算(深度预扫描/解析/防火墙三闸/schema 作用域/保留表/行级改写)
  以 Rust 重写,经 maturin + PyO3 编译为原生扩展;Python 包保留为薄门面,
  公开 API(`parse`/`GuardArtifact`/`self_check`/常量)签名不变,版本 0.2.0。
- 解析器换用 sqlparser-rs(Postgres 方言);清单唯一定义处仍在 `liannu.rules`,
  经门面注入原生侧,不在 Rust 重复字面值。
- 已知行为差异显式登记:PARSE_ERROR 明细文本随解析器变化(分类前缀与拦截
  方向不变),基线回放对此类期望放宽为前缀比对;parse 期深度兜底从
  RecursionError 捕获改为显式 AST 深度上限,受控拒绝契约不变。
- 消费方适配仅一处:agent `sqlguard._from_artifact` 改用门面根语句访问器,
  不再对引擎产物做 sqlglot isinstance;api 侧零改动。
- 构建链收尾:Makefile `liannu-check` 增加 cargo 门禁;CI 增加 Rust 工具链;
  Docker 构建期安装工具链;两消费方 `==` pin 同步 0.2.0。

## Non-goals

- 不改判定语义与 reason 词表(`BLOCKED_ROOT:`/`RESERVED_TABLE:` 等逐字保留),
  不改 shadow/primary 灰度架构与降级路径,不动内置权威路径(sqlglot)。
- 不改 `kongming.datascope.rewrite`、`kongming.sqlfw.firewall` 内置实现,
  不改对拍 fixture 的冻结期望值(仅回放比对规则放宽 PARSE_ERROR 类)。
- 不引入 libpg_query/WASM/独立进程形态(ADR-017 已否决)。
- 不动 spec 行为契约:本变更是实现层替换,`specs/` 无 deltas。

## Capabilities

### Modified Capabilities

- 无(spec 只写行为,行为不变;实现选择由 ADR-017 承载)

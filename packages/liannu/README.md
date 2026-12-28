# liannu · 连弩

> 损益**连弩**,**木牛**流马,皆出其意。——《三国志·蜀书·诸葛亮传》
> 与木牛同出处的孔明发明:守城武备(SQL 安全防火墙);「一弩十矢俱发」——单遍解析,一次产出防火墙判定 / 作用域校验 / 保留表 / 行级改写多路结果。

Kongming 的 SQL 安全引擎:一次解析同时产出防火墙判定、schema 作用域校验、
保留表拒读与行级改写所需结构,消除执行链路上的重复解析;以显式深度上限把
深嵌套 SQL 变为受控 `DEPTH_EXCEEDED` 拒绝。

**纯进程内计算库**:解析/判定/改写由原生核心 `liannu._native`(Rust,
sqlparser-rs PG 方言)承载,经 PyO3 门面暴露,构建链见 ADR-017;
无网络、无凭证、无 DB 访问。判定规则与消费方 kongming 的内置实现
(sqlfw/datascope)一比一移植,行为等价以冻结的对拍 fixture 门禁保证
(`tests/fixtures/kongming_baseline.json`;PARSE_ERROR 明细文本随解析器变化,
回放按分类前缀比对)。

## API 一览

```python
from liannu import GuardArtifact, parse, self_check, DEFAULT_MAX_DEPTH

# 单遍解析(深度预扫描 → sqlglot 单次 parse)
art = parse("SELECT * FROM tenant_a.goods WHERE id = 1")

art.check_firewall()  # Verdict(passed, reason) 只读根白名单/写节点/危险函数
art.check_schema_scope({"tenant_a", "public"})  # 显式 schema 限定白名单
art.check_reserved_tables()  # 保留表/保留 schema/CTE 遮蔽
art.main_table_ref()  # (表名, 显式 schema|None) | None(行级改写结构)
art.apply_scope_filter("USER_EQ", "create_by", ["u-1"])
# → (改写后 SQL, {"km_ds_0": "u-1"}):谓词 AND 进最外层 WHERE,参数化绑定,
#   占位符渲 :name 风格(SQLAlchemy text() 参数)
```

`Verdict` 为不可变值对象;reason 字符串与 kongming 内置实现逐字一致
(`PARSE_ERROR:` / `EMPTY_STATEMENT` / `BLOCKED_ROOT:` / `BLOCKED_INTO` /
`BLOCKED_NODE:` / `FORBIDDEN_FUNC:` / `CROSS_SCHEMA:` / `RESERVED_TABLE:`),
消费方影子对拍以此为键。唯一新增 reason 是 `DEPTH_EXCEEDED:`(受控拒绝,
内置路径无此形态——内置路径深嵌套直接 `RecursionError`)。

## 深度上限(机制)

深度防护三层,超限一律受控拒绝(`DEPTH_EXCEEDED`,异常永不逃逸):

1. **括号深度预扫描**(词法,不进解析):引号/注释/Dollar 引用内的括号不计数,
   超过 `max_depth` 直接拒绝;
2. **AST 深度上限**(解析后):预扫描只看括号,括号外深链(超长算子链、
   深函数嵌套)由解析产物的树深上限兜底;
3. **解析器递归上限**:解析器自身递归保护触发的失败同样归入
   `DEPTH_EXCEEDED` 受控拒绝。

默认上限取 **32**(DEFAULT_MAX_DEPTH):远超 LLM 生成 SQL 的实际形态
(通常 ≤10 层)。可配置(`parse(sql, max_depth=N)`)。原生解析无
`RecursionError` 爆栈形态,运行时兜底已由显式上限取代(ADR-017)。

## 对拍 fixture

`tests/fixtures/kongming_baseline.json` 由消费方 kongming 侧导出脚本
(基于其内置实现与既有测试资产/evals gold)冻结生成,重复运行 diff 为空。
`test_baseline_replay.py` 将引擎 API 回放结果与冻结期望逐例比对——
规则移植漂移即测试红。深嵌套样本在 fixture 的 `depth_cases` 节,
仅钉引擎受控行为(内置路径无对应形态)。

## 位置与门禁

**定性:第 1 代引擎留存。** 生产消费的 SQL 安全引擎是独立仓
`longzhong/liannu` 发布的 PyPI 包 `liannu==3.x`,apps/api 与 apps/agent 均从
PyPI registry 解析,**不经本目录 path 依赖**。本目录作为一代引擎的行为基线
资产保留:`make check` 的 `liannu-check` 目标对其跑 Rust 侧 cargo
fmt/clippy/test + Python 侧全量门禁,冻结对拍 fixture
(`tests/fixtures/kongming_baseline.json`)回放保证引擎可替换性留证(ADR-017)。
引擎为纯计算库,不触 DB 驱动。

**本目录版本号(pyproject/Cargo 0.2.0)不代表任何发布版本,勿据此发版。**

**开发环境需 Rust 工具链(cargo ≥1.85)**:`uv sync` 经 maturin 构建原生扩展;
CI 的 runner 自带 rustup/stable,Docker 构建期在 deps 阶段安装工具链。

新引擎(3.x)的开发、发布与 kongming 两进程的 `==` pin 同步,均在独立仓
完成;本目录不随其升版。

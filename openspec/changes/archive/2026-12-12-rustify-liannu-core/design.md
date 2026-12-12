# 设计:liannu 核心 Rust 化

## 结构

```
packages/liannu/
├── Cargo.toml              # maturin 混合包(pyproject 仍是 PEP 621 入口)
├── pyproject.toml          # build-backend 换 maturin;Python 侧配置不动
├── src/                    # Rust 核心(纯计算,零 IO)
│   ├── lib.rs              # PyO3 模块 _liannu_native:注入清单 + 各入口
│   ├── depth.rs            # 括号深度预扫描(与 Python 版逐字同语义)
│   ├── ast.rs              # 语句根分类名映射(sqlglot 词表:Select/Union/…)
│   ├── rules.rs            # 三闸判定(常量经参数注入,不持字面值)
│   ├── rewrite.rs          # 行级改写(AST 改写 + :name 占位符反渲染)
│   └── artifact.rs         # 单遍解析产物(解析门 + 三闸 + 改写入口)
└── liannu/                 # Python 薄门面(公开 API 不变)
    ├── __init__.py         # parse/self_check/常量 re-export,__version__ 0.2.0
    ├── rules.py            # 清单唯一定义处(不变;READONLY_ROOTS 仍 sqlglot 类)
    ├── verdict.py          # Verdict 值对象(不变)
    ├── native.py           # 原生模块加载 + 清单注入(内部)
    ├── artifact.py         # GuardArtifact:字段/方法签名不变,委托原生;
    │                       # 新增根语句访问器(first_root_name/is_readonly_root)
    ├── depth.py            # max_paren_depth 委托原生(消费方/测试 import 面不变)
    ├── rewrite.py          # apply_scope_filter/main_table_ref 委托原生
    └── fixtures.py         # 回放比对:PARSE_ERROR 类期望放宽为前缀比对
```

## 关键决策

1. **门面持有全部 Python 可见类型**:Verdict/GuardArtifact 是纯 Python 类,
   原生只返回数据(元组/字典);消费方拿到的对象形态与今天一致,
   `artifact.sql/dialect/depth_exceeded/depth_reason/parse_error/max_depth`
   字段逐字保留。
2. **statements 字段退化为内部形态**:不再暴露 sqlglot AST;唯一外部读者是
   agent `sqlguard._from_artifact`,改为用访问器
   (`first_root_name()`/`root_is_readonly()`),判定词表
   (`BLOCKED_ROOT: Delete` 等)由原生映射层保证逐字一致。
3. **占位符渲染**:原生侧 `:name` 风格占位符(与 sqlglot 定制方言产物对齐),
   基线冻结的 14 次改写产物逐字节比对是验收线。
4. **GIL**:原生入口经 `allow_threads` 释放 GIL(纯计算无 Python 访问),
   FastAPI/agent 并发下解析不占解释器。
5. **解析门语义**:预扫描(词法,含 dollar 引用/嵌套块注释)超限直接受控
   拒绝;解析后 AST 深度超 `max_depth` 同样收敛 `DEPTH_EXCEEDED`(替代
   RecursionError 兜底)。解析失败一律 `PARSE_ERROR:` + 原生报错文本。

## 迁移/回退

- 版本 pin `liannu==0.2.0` 随包同升,消费方 uv.lock 同步;回退 = pin 回
  0.1.4(sqlglot 纯 Python 实现仍完整保留于 git 历史,可按 tag 回退)。
- 上线默认仍 shadow:引擎差异只进观测队列,内置权威判定不动;切 primary
  由消费方既有模式开关决定,不在本变更范围。

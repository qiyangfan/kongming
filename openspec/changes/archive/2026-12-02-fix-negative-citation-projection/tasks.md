# Tasks: fix-negative-citation-projection

## 1. 实现

- [x] 1.1 citations 增加分句级负向断言引用剔除;doc_answer 净化后按存活
  标记重算 sources。
- [x] 1.2 trace 记录负向剔除计数,不新增公开响应字段。

## 2. 验证

- [x] 2.1 纯负向、混合分句、非键括号三组单测通过;doc_answer 节点测试
  覆盖 sources 清空与正向引用保留。
- [x] 2.2 `make agent-check` 通过(842 passed)。
- [x] 2.3 `openspec validate --all --strict` 通过;归档本变更。

# 任务

## 1. spec 同步

- [x] 1.1 `文档管理与隔离` 增补列表有界化与文档名分隔符拒收要求及场景。
- [x] 1.2 `文档实体角色索引与异步抽取` 增补手动补抽失败语义(502 + 保留排队作业)
  及场景。

## 2. 验证与记录

- [x] 2.1 `openspec validate --all --strict` 全绿。
- [x] 2.2 归档:spec deltas sync 进 `openspec/specs/document-rag/spec.md`。

## 实施记录

- 代码与契约产物已在既有改动中落地,本次只补 spec 缺口;端点行为与错误码未改。

# 任务

## 1. spec 同步

- [x] 1.1 `文档答案来源标注与同主体枚举` 的下发数量口径改为上限二十条 + 预算裁剪
  允许更少并随 trace 下发。
- [x] 1.2 增补引用合法集要求与场景(只认实际下发的块)。

## 2. 验证与记录

- [x] 2.1 `openspec validate --all --strict` 全绿。
- [x] 2.2 归档:spec deltas sync 进 `openspec/specs/knowledge-qa/spec.md`。

## 实施记录

- 实现侧(`doc_answer_prompt` 的预算裁剪与下发集回传)已在既有改动中落地,本次只补
  spec 缺口,不触碰代码与提示词。

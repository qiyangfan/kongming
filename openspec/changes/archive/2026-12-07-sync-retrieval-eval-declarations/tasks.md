# 任务

## 1. spec 同步

- [x] 1.1 `检索评测集结构` 增补 `top_k` / `min_macro_recall` 声明与装载期校验要求,
  补一条声明字段的 Scenario。
- [x] 1.2 `Recall@k 指标与基线红线` 的 k 口径改为题集声明的检索窗口(缺省 5)。

## 2. 验证与记录

- [x] 2.1 `openspec validate --all --strict` 全绿。
- [x] 2.2 归档:spec deltas sync 进 `openspec/specs/retrieval-eval/spec.md`。

## 实施记录

- 实现侧(`evals/retrieval_dataset.py` 的 `top_k` / `min_macro_recall` 与范围校验)
  已在既有改动中落地,本次只补 spec 缺口,不触碰代码与题集。

# Tasks

## 1. 下线评测工件

- [x] 1.1 删除 `apps/api/evals/wiki/` 下的评测脚本、题集、报告与页面数据。
- [x] 1.2 删除 `apps/api/tests/test_wiki_eval.py`，确认全仓无 Wiki 评测代码引用。
- [x] 1.3 在 `apps/api/evals/README.md` 保留 26 题对照结论与下掉决策，不作为可执行评测入口。

## 2. 收敛行为契约

- [x] 2.1 在 `retrieval-eval` 主规格删除 Wiki 问答对照、Wiki 来源有效性、独立题集逐题核验与 Wiki 试验报告四条要求。
- [x] 2.2 保留默认题集、K8s 题集、负例题集、BM25 对照、指标纯函数与回归红线要求。
- [x] 2.3 运行 `openspec validate --all --strict` 与相关测试，确认规格与实现一致。
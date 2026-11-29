# Proposal: remove-wiki-eval(下线 Wiki 问答评测)

## Why

Wiki 问答对照 26 题的结论为 keep 未达 +5pp:wiki_first/parallel 跨资料与 raw
持平，引用支持 <95%，主题页维护成本高且产品没有 Wiki 入口。评测代码、题集、
报告与测试已删除，但 `retrieval-eval` 主规格仍保留四条 Wiki 要求，形成
规格与实现不一致。

## What Changes

- 从 `retrieval-eval` 行为契约移除 Wiki 问答对照、Wiki 来源有效性、独立题集
  逐题核验和 Wiki 试验报告四条要求。
- 保留默认文档检索评测、K8s 真实文档评测、负例题集、BM25 对照及现有指标与
  回归红线要求。
- 保留 `apps/api/evals/README.md` 中的下掉结论与边界记录，不恢复 Wiki 页面、
  检索路径或评测脚本。

## Non-goals

- 不删除现有文档检索、K8s 题集、默认题集或负例题集。
- 不改变文档检索召回、融合、精排、引用键或问答行为。
- 不新增主题页、知识图谱或替代性知识组织产品入口。
- 不把 Wiki 结论外推为实体图或 GraphRAG 的收益证据。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `retrieval-eval`:移除 Wiki 专属评测要求，保留其余检索质量评测契约。

## Impact

- 仅影响 OpenSpec 行为契约与评测文档的现行口径；代码、数据库、公开 API、
  部署配置与用户问答链路不变。
- 历史 Wiki 报告已删除，结论保留在 `apps/api/evals/README.md`；不保留可执行
  的 Wiki 评测路径。
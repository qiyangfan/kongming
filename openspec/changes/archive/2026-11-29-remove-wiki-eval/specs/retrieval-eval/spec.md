# Spec Delta: retrieval-eval

## REMOVED Requirements

### Requirement: Wiki 问答对照

**Reason**: 26 题对照结论为 keep 未达 +5pp，主题页维护成本高且产品无问答入口；评测代码、题集与报告已删除，不再维护该对照能力。

**Migration**: 不做数据迁移。需要文档问答评测时使用默认 28 题、K8s 63 题与负例 12 题；需要主题页式知识组织时另立提案，不复用已删除的 Wiki 评测脚本。

### Requirement: Wiki 评测来源有效性

**Reason**: 该要求只服务于 Wiki 主题页的原文引用校验；Wiki 评测能力已下线，相关评测工件不存在。

**Migration**: 不做迁移。文档问答的引用来源由现有 `document-rag` 的父块、引用键与租户/数据源隔离规则约束。

### Requirement: 独立题集与逐题核验

**Reason**: 该要求描述的是 Wiki 对照的题集与主题页逐题核验流程；主题页生成与对照已删除，保留会与现行评测入口冲突。

**Migration**: 不做迁移。现有检索题集继续使用 `retrieval_eval.yaml`、`k8s_eval.yaml` 与 `negative_queries.yaml` 的既有结构与静态自检。

### Requirement: Wiki 试验结论与报告

**Reason**: 该要求只约束 Wiki 对照的结论与报告格式；对照能力及历史报告随 Wiki 评测下线。

**Migration**: 不做迁移。保留 `apps/api/evals/README.md` 中的历史结论记录，供后续检索质量决策参考。
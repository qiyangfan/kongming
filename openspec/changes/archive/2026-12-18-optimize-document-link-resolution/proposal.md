# Proposal

## Why

文档实体链接的异步编排集中在 `documents_service.py` 的 `_apply_entity_links` 中，候选加载、父块证据选择、链接图回退、结果合并与计划投影交织在同一函数里。图回退对每个候选目标逐个读取父块，而仓储已有批量读取接口；候选数增加时会产生重复数据库往返。

当前 `document-rag` 规格已定义链接优先级、证据选择、结果合并、失败回退以及主检索与试跑同源要求。本变更只整理内部职责并批量读取图候选证据，不改变可观察行为，因此不新增或修改行为规格。

## What Changes

- 将实体链接编排拆成边界清楚、可独立核对的步骤，保留 `documents_linker.py` 中纯候选选择逻辑的职责。
- 先解析前跳链接图中的有效目标，再一次批量读取这些目标的父块，消除按候选目标逐个查询的往返。
- 为候选选择、证据命中、并列排序、计划投影、异常回退和仓储调用次数补充回归验证。
- 保持主检索与试跑共享现有召回阶段，不改变响应结构或持久化结构。

## Non-goals

- 不重构整个 `documents_service.py`、`documents_repo.py` 或其他 RAG 流程。
- 不改变精确别名、画像、上下文、代词及链接图的优先级、阈值、目标上限、父块预算或排序规则。
- 不引入按分支建类的 Strategy/Chain of Responsibility 框架；目前候选规则固定且有序，使用清楚的纯函数与阶段函数即可。
- 不修改 OpenAPI、数据库 schema、租户隔离、模型调用、导入作业、实体图主召回或 SQL 防火墙。
- 不新增依赖、运行时配置或新的检索行为。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

无。现有 `document-rag` 行为契约保持不变；本变更在 `.openspec.yaml` 中声明 `skip_specs: true`。

## Impact

- 影响 `apps/api/kongming/rag/documents_service.py`、`documents_linker.py` 及可能新增的实体链接编排模块。
- 影响 `apps/api/kongming/rag/documents_repo.py` 的既有批量父块读取调用方式，不要求数据库迁移。
- 更新 `apps/api/tests/test_doc_profiles.py` 中的纯逻辑与仓储协作验证；必要时补充与主检索/试跑共用路径的回归验证。
- 不改变 API、内部响应结构、依赖或部署配置。

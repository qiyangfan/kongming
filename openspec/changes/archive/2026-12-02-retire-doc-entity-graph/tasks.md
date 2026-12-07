# Tasks: retire-doc-entity-graph

## 1. 规格与迁移

- [x] 1.1 规格移除四个实体需求（索引与抽取、扩展召回、邻居扩展、覆盖可观测），
  复合问句需求以新名「复合问句分句补检」重立并删除图场景，用量上报需求删除
  `doc_entity` 归因句。
- [x] 1.2 新增迁移 0084 幂等 drop `rag.document_chunk_entities`；0063 不回改。
- [x] 1.3 更新 ADR-015 状态为未采纳并记录回退结论；路线图同步。

## 2. 代码删除

- [x] 2.1 删除 `entity_extract.py`、`export_entity_edges.py` 与实体抽取测试；
  共用测试夹具移入 `tests/doc_helpers.py`。
- [x] 2.2 删除仓储实体查询/覆盖统计/邻居查询与 `EntityGraphPort`。
- [x] 2.3 删除检索编排中的查询实体路、邻居路与 RRF 第三/第四路。
- [x] 2.4 删除上传补抽取、`POST /documents/{doc_id}/enrich`、试跑
  `entity_graph`/`paths.entity`/`paths.neighbor` 与相关 schema。
- [x] 2.5 删除 `KM_DOC_ENTITY_*` 配置、prod 校验、dev 告警与 `.env.example`。

## 3. 契约与文档

- [x] 3.1 `make contracts` 重新生成 OpenAPI/前端类型；管理端字段删除。
- [x] 3.2 更新 evals/README 消融节（标注已退役）、model-providers、HANDOFF。
- [x] 3.3 确认文档画像/实体链接/二次取证代码与规格零改动。

## 4. 验证

- [x] 4.1 全仓 grep 无 `doc_entity`/`entity_graph`/`document_chunk_entities`
  运行时代码残留（历史迁移、归档变更与评测记录除外）。
- [x] 4.2 `make api-check`（2033 passed/10 skipped，覆盖率 78.06%）与
  `make agent-check`（842 passed）通过；web/admin `typecheck` 通过。
- [x] 4.3 `openspec validate --all --strict` 通过；归档本变更。

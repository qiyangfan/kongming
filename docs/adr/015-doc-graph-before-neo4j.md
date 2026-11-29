# ADR-015: 文档检索先做实体图增强,完整 GraphRAG/Neo4j 后置

日期: 2026-11-29

状态: 提议(由 `openspec/changes/add-doc-entity-graph-index` 实施;变更
验收通过后转已接受;未实施前不据此改生产行为)

## 背景

K8s 真实文档 63 题当前 Recall@5 0.810、全跳 0.651;跨文档 25 题
0.640/0.360,主要失败形态是 gold 父块不在首轮候选。库内
`rag.document_chunk_entities` 仅 101 行/79 个规范名,实体抽取缺省关;
现有实体路只做「问句实体 → 共享实体子块」,没有种子块实体的邻居扩展。

完整 Microsoft GraphRAG 的管线是 LLM 实体/关系抽取 → 社区层级 →
社区摘要 → Local/Global Search;其成本主要在逐 chunk 建图,强项是
跨文档连接与语料级整体理解。Neo4j 是属性图数据库,强项是深链/变长
遍历/图算法;当前问题只需要 1 跳共现桥接,规模为千级父块、万级子块。

## 决策

1. **现在引入 GraphRAG 的图增强检索思想**:实体索引 + 首轮命中种子实体
   + 一跳邻居扩展 + RRF,使用现有 Postgres 伴表与索引,不新增图库。
2. **现在不引入完整 GraphRAG**:不做 LLM 社区层级、社区摘要、全局搜索;
   不做无 provenance 的自由关系本体。
3. **现在不引入 Neo4j/Aura**:当前不是图数据库问题;先证明实体覆盖与
   邻居扩展的增益。未来若出现深链、图算法、规模/延迟或图原生查询的
   证据,按新 ADR 评估,不把 Neo4j 作为预埋层。

## 理由

+ 当前规模与深度用 Postgres joins/递归 CTE 足够;伴表已有租户/数据源
  过滤、级联清理和规范化 join 键。
+ Neo4j 会增加第二套存储、双写/同步、备份、监控、凭证、故障域和测试
  矩阵;在没有图查询需求前是确定性负债。
+ 完整 GraphRAG 的社区摘要适合全局/综述问题;当前 103 个文档题是局部
  事实问答,不能用它替代父块召回。
+ 这不是“Neo4j 不适合”:它适合深链和图算法,只是当前问题不需要。也
  不是偷懒:本决策要求先完成实体覆盖、A/B 消融和跨文档指标验收,失败
  就回退,而不是靠换库制造进展。

## 后果

+ `add-doc-entity-graph-index` 以现有实体伴表实现,默认关,可回退;
+ 若邻居路不达门槛,保留实体关/仅查询实体路,不启用;
+ 若未来要完整 GraphRAG/Neo4j,迁移边界为派生图读模型:Postgres 仍是
  事实源,图库可批量重建,不迁移主数据。

## 重开条件

满足任一才重开 ADR 并做基准:

+ 问题需要 ≥3–4 跳变长路径,或社区发现/PageRank 等图算法;
+ 图规模/并发使 Postgres 邻居查询超过既定延迟预算;
+ 产品需要语料级全局综述,且已建立对应 global question set;
+ 图原生查询/可视化成为产品核心。

## 参考

+ Microsoft GraphRAG: <https://microsoft.github.io/graphrag/>
+ GraphRAG 成本说明:
  <https://techcommunity.microsoft.com/blog/azure-ai-foundry-blog/graphrag-costs-explained-what-you-need-to-know/4207978>
+ Neo4j Cypher 概览:
  <https://neo4j.com/docs/cypher-manual/current/introduction/cypher-overview/>
+ Neo4j 集群(Enterprise):
  <https://neo4j.com/docs/operations-manual/current/clustering/introduction/>
+ PostgreSQL 递归 CTE:
  <https://www.postgresql.org/docs/current/queries-with.html>

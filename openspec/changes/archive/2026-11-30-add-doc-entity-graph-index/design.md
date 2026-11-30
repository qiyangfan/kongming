# Design

## Context

### 当前检索与实体数据

文档检索的既有形态是:子块向量 top-8 + 子块全文 top-8(+ 可选查询实体路)
→ RRF → 父块 top-5;实体路已存在,但只在 `KM_DOC_ENTITY_ENABLED=true`
时注入,且只做「问句实体 → 共享实体子块」的 join。现有规格
`document-rag` 已定义实体抽取、陪伴表、查询实体路与降级,不在本变更重复。

本机实测(2026-11-29,评估栈 18000/18001):

- 文档 135 篇,父块 1,676,子块 4,498;
- `rag.document_chunk_entities` 仅 101 行、79 个 distinct
  `name_normalized`;实体抽取缺省关,实体路对当前语料近似空转;
- K8s 63 题:macro Recall@5 0.810、全跳 0.651;跨文档 25 题
  0.640/0.360;同文档 20 题 0.850/0.700;
- 默认 28 题 0.964/0.929、规模 74 题 1.000/1.000(不回归红线);
- parent_top_k 放宽到 8/10 只能把全跳从 0.651 提到 0.746/0.778,
  说明「只加父块配额」不是根因,跨文档的候选连接仍需新增证据路。

### 外部研究结论(问题边界)

- Microsoft GraphRAG 官方文档把图索引拆成:文本单元 → 实体/关系/关键
  声明抽取 → 社区层级 → 社区摘要;Local Search 从实体 fan-out 到邻居,
  Global Search 用社区摘要回答全局问题。它明确针对「基线 RAG 无法把分散
  事实连起来」与「需要对大语料整体理解」两类问题
  (<https://microsoft.github.io/graphrag/>)。
- Microsoft 的成本说明给出关键事实:建图成本主要来自对每个 chunk 的 LLM
  实体/关系抽取,embedding 成本相对很小;GraphRAG 并非所有场景都更贵或
  更好,必须先在小样本上 benchmark
  (<https://techcommunity.microsoft.com/blog/azure-ai-foundry-blog/graphrag-costs-explained-what-you-need-to-know/4207978>)。
- Neo4j 的 Cypher 面向属性图遍历/关系查询,适合把关系作为一等公民;它
  不是「让向量检索自动变好」的插件
  (<https://neo4j.com/docs/cypher-manual/current/introduction/cypher-overview/>)。
- PostgreSQL 原生支持 `WITH RECURSIVE`、SEARCH BFS/DFS 与 CYCLE 检测,
  对浅层、已知深度的图遍历足够
  (<https://www.postgresql.org/docs/current/queries-with.html>)。
- Neo4j 集群是高可用/读扩展能力,官方文档标注为 Enterprise Edition;
  Community Edition 为 GPLv3。引入独立图库不是只加一个 Python 依赖
  (<https://neo4j.com/docs/operations-manual/current/clustering/introduction/>,
  <https://github.com/neo4j/neo4j>)。

## Goals / Non-Goals

**Goals:**

- 在不引入独立图数据库的前提下,用现有子块实体索引补一条**一跳实体图
  邻居路**,提升跨文档/多跳候选覆盖率。
- 先把实体索引从「缺省空转」变成「有覆盖、可观测、可回填」。
- 用同一题集证明:实体图是否比查询实体路/父块扩量更有增益,且不回归
  单跳、默认和规模集。

**Non-Goals:**

- 不做完整 GraphRAG(社区层级/社区摘要/全局搜索)。
- 不做实体关系本体、LLM 自由生成边、跨语言实体对齐。
- 不引入 Neo4j/图数据库/图算法服务。
- 不改变公开契约、前端、精排和稳定引用键。

## Decisions

### D1 图模型:复用现有子块×实体伴表,不新增图库

第一版把图看成**二部图**:子块节点 ↔ 规范实体节点;边来自
`rag.document_chunk_entities` 的 `(chunk_id, name_normalized)`。邻居查询
就是「共享 ≥N 个实体的其他子块」,不需要预计算全局边表,也不需要图数据库。

理由:

- 当前图深度只需 1 跳;规模为 10^3 父块、10^4 子块、实体行即使开启抽取
  也预计 10^4–10^5 量级,Postgres 现有 `(tenant_id, datasource_key,
  name_normalized)` 索引足以支撑;
- 陪伴表已经按文档/块级联清理,天然满足租户/数据源双过滤与删除一致性;
- 不引入第二份事实源,不需要双写、同步、备份、权限和跨库一致性。

如后续需要显式关系边(不是共现),再单独加
`document_entity_relations` 或等价表,并带父块 provenance;不在本变更
预建空表。

### D2 查询路径:首轮命中 → 种子实体 → 一跳邻居 → RRF

新增 `seed_entity_neighbor` 路径,与既有查询实体路并列:

1. 首轮向量/全文各取 top-K(既有 `_CHILD_TOP_K=8`),取融合/首轮命中中
   前 `seed_limit` 个子块作为种子;
2. 从种子子块取规范化实体集合(去重,最多 `entity_seed_max`);
3. 在伴表中查共享这些实体、且不在种子集合中的子块,按共享实体数降序;
4. 仅保留共享实体数 ≥2 的候选(沿用现有 `_ENTITY_MIN_SHARED=2` 的
   结构性证据,避免单实体泛词桥接);
5. 按 `neighbor_quota` 截断后与向量/全文/查询实体路做 RRF,再回填父块
   top-5。

只做一跳,不做递归;种子来自首轮命中而不是全库扫描,避免把图扩展变成
全表扫描。所有过滤与既有实体路同口径(tenant+datasource;文档可见性由
现有文档范围约束)。

### D3 索引覆盖:先让实体索引有数据,再谈图增益

当前实体抽取缺省关;不先回填,邻居路没有候选。实施顺序:

1. 在评估/目标数据源显式开启实体抽取,对目标语料调用既有 enrich;
2. 记录覆盖率:文档、父块、子块三层「有实体」比例与实体行数;
3. 覆盖率达到预设下限才启用邻居路;否则保持关,不把空索引包装成能力。

不在本变更加重抽模型;沿用现有 `DocEntityExtractor` 与规范化逻辑。抽取
失败的文档仍按既有规则降级无实体,不阻断上传/检索。

### D4 开关、配额与降级

新增部署级开关(名待实现定,例如 `KM_DOC_ENTITY_GRAPH_ENABLED`)与:

- `seed_limit`(种子子块数,默认 5)
- `entity_seed_max`(种子实体数,默认 20)
- `neighbor_quota`(邻居子块配额,默认 20)

缺省关闭,与「能力从未存在」不可区分;仅当实体抽取开启且覆盖率达下限
时才由部署显式开启。邻居查询异常/超时降级为空路,不阻断既有两路;降级
计入可观测。公开 API、上传响应形态不变。

### D5 评测:先消融,后上线

同一评估栈、同一语料:

- A 组:实体抽取关(现状);
- B 组:实体抽取开、仅既有查询实体路;
- C 组:实体抽取开 + 新增种子邻居路。

报告 K8s 63(跨文档 25/同文档 20)、默认 28、规模 74;指标为 macro
Recall@5、全跳率、逐路 Recall;文档问答看来源命中与引用。预登记门槛:

- 跨文档全跳相对 B 组提升 ≥5pp,或至少 ≥3 个净恢复题;
- 单跳、默认、规模集不回归;实体图路关闭时逐字一致;
- 若 C 不优于 B,不启用,保留 B/关;若图路只在少量题上提升但引入
  明显延迟或噪声,也回退。评估结果写 README 基线行,不修改旧行。

### D6 为什么不是 Neo4j:不是不适合,是当前没必要,也不是偷懒

稳定裁决见 `docs/adr/015-doc-graph-before-neo4j.md`;本节是实现期依据。

**结论:第一版明确不引入 Neo4j。** 理由不是「Neo4j 不好」:

- Neo4j 的优势在深链/变长路径/图算法/关系优先查询;本项目当前是
  1 跳、已知深度、按实体名 join,Postgres 递归 CTE/索引 joins 足够;
- 当前库内实体只有 101 行/79 名,即便开启抽取也预计 10^4–10^5 边,
  远未到需要独立图库的规模;
- 引入 Neo4j 会增加第二套存储、双写/同步、备份/恢复、监控、驱动与
  凭证、租户过滤、故障域和测试矩阵;对当前单体部署是负债,不是收益;
- Neo4j Community GPLv3;集群/高可用属 Enterprise 能力;我们当前不需要
  集群,但也不应为了「看起来像图」而承担一套新运维面;
- 真正需要图数据库的触发条件是可验证的:多跳深度 ≥3–4、需要社区发现/
  PageRank 等算法、图规模/并发使 Postgres join 超过延迟预算、或需要
  图原生查询/可视化成为产品核心。到那时用基准和 ADR 决策,而不是现在
  预建。

因此本变更是**用现有索引证明图路是否有效**;若 C 组仍达不到目标,下一步
应优先做实体关系抽取/候选策略或数据覆盖,而不是直接换 Neo4j。若证据显示
瓶颈是深链遍历或图算法,再立项评估 Neo4j。

### D7 可迁移边界:现在不引入 Neo4j,但不把后路焊死

本提案不把图语义写进路由/业务代码,而是收在检索侧窄端口(TTL:实体名
集合 → 邻居子块候选;由实现决定 SQL 或图库)。实体与共现边始终是文档/
实体伴表的派生物,不是主数据;图库未来只能作为**只读派生视图**,不能
成为唯一事实源。

若未来确实出现深链/图算法/规模翻转,迁移成本是可控的:

- 端口优先:换实现只替换 graph adapter,RRF/父块/引用语义不变;
- 数据可重建:实体、块、provenance 可批量导出/回灌,不需要停写主库;
- 一致性:Postgres 仍是主库,Neo4j 可作为派生读模型,避免双主;
- 回滚:关闭图 adapter 即回到现有实体路/两路。

因此“现在不引入”不等于“以后一定要大改”;真正昂贵的是场景判断错和
把主数据锁进图库,而不是换一个实现。若未来翻转,需按 ADR 记录端口迁移、
双写/批同步、备份与回滚。

### D7.1 导出形态(未来图库重建边界)

`apps/api/scripts/export_entity_edges.py` 固化实体/共现边的导出形态:每行
JSONL 携带 `tenant_id`、`datasource_key`、`document_id`、`document_name`、
`parent_id`、`parent_seq`、`parent_source_ref`、`child_id`、`child_seq`、
`child_source_ref`、`entity_name`、`entity_name_normalized`。主键一律 UUID
文本,按文档/父块序号/子块序号/规范化实体名稳定排序,支持 limit/offset
增量导出。图库只能消费该派生流重建读模型,Postgres 伴表仍是唯一事实源;
不回写、不双主。

### D8 实施结论(2026-11-30,同栈同语料)

实体抽取回填:default/default 125 文档中 115 篇有实体(10 篇大文档
`reason=unavailable` 降级无实体);父块 1,260/1,653、子块 3,331/4,475
(74.4%)、实体行 17,189、规范名 5,772。门禁默认 `min_coverage=0.3`、
seed=5、seed_entities=20、neighbor_quota=20。覆盖率观测随既有
`/system/document/retrieval-probe` 的 `entity_graph.coverage` 返回,不新增
独立公开端点(遵守提案非目标)。

同一评估栈、同一语料、top-5 的 A/B/C(macro Recall@5/全跳率):

- A 实体关:K8s 63 题 0.807/0.635(跨文档 0.640/0.360)、默认 28 题
  0.964/0.929、规模 74 题 1.000/1.000。
- B 实体开(仅查询实体路):K8s 0.762/0.603(跨文档 0.640/0.400)、默认
  0.964/0.929、规模 1.000/1.000。查询实体路单独已使 K8s 同文档
  0.800/0.600、单跳 0.889/0.889,低于 A。
- C 实体开+邻居路:K8s 0.677/0.492(跨文档 0.560/0.320)、默认
  0.857/0.786、规模 0.993/0.986;邻居路逐路 Recall 0.198/0.000/0.000。
  邻居候选并入 RRF 后挤占向量/全文命中,质量低于 B。

结论:预登记门槛未过(跨文档未较 B 提升 ≥5pp,也无净恢复 ≥3 题;
单跳/默认/规模同时回归),**不启用**。代码与开关保留但默认关
(`KM_DOC_ENTITY_ENABLED=false`、`KM_DOC_ENTITY_GRAPH_ENABLED=false`),
评估/目标环境可显式开启;后续需先修复查询实体路的单跳回归,再重评
邻居候选的融合策略。延迟未见稳定额外开销(C 58.28/23.16/57.69s vs
B 68.38/28.81/71.98s,题集顺序同)。

Neo4j 取舍复核:本轮证据仍是 1 跳共现与 10^4 实体行,没有深链/图算法/
规模翻转;不另立 ADR、不引入图库。实体/边导出形态见 D7.1。

## Alternatives Considered

### A. 只扩 `parent_top_k` / 候选池

已有诊断:top8/top10 只能把全跳 0.651 → 0.746/0.778,且会扩大上下文与
噪声;它不能解释跨文档缺父块的根因。否决为本变更主方案,保留为对照。

### B. 只开启既有查询实体路

已有实体路只吃问句实体;当前实体覆盖近空,且问句实体未必是种子块实体。
作为 B 组消融保留;不单独上线。

### C. 建立显式实体关系表 + 图算法

能表达「A 导致 B」等关系,但需要 LLM 关系抽取、provenance、关系去重与
更重的索引;当前跨文档问题先由共现邻居验证。放在后续变更。

### D. Neo4j / Aura

见 D6。当前不选;不是功能上不能,是规模/深度/运维收益不成立。若未来
需要深链/图算法,重新以 ADR 评估。

### 方案对比(当前实现 / 本提案 / Neo4j / 完整 GraphRAG)

| 维度 | 现有 Postgres 伴表 + 本提案邻居路 | 引入 Neo4j | 完整 GraphRAG |
|---|---|---|---|
| 当前问题匹配 | 1 跳实体共现,直接补候选 | 能表达深链/变长遍历,但当前只用到 1 跳 | 社区摘要适合全局/综述,不直接解决 0.360 的父块召回 |
| 规模 | 1,676 父块/4,498 子块;实体行预计 10^4–10^5 | 同规模下独立图库无明显优势 | 需 LLM 全量建图+聚类+摘要,成本随 chunk 线性涨 |
| 复杂度 | 复用伴表与索引;只加查询函数/开关 | +1 有状态服务、驱动、凭证、备份、监控、双写同步 | 建图管线/社区层级/摘要/版本迁移 |
| 兼容/一致性 | 同库事务,租户/数据源过滤原生 | 需双写或派生同步;两库一致性/删除级联另做 | 同 Neo4j 风险 + 摘要过期 |
| 测试 | SQL/租户/降级/配额可确定性测试 | 需图库容器/集成测试,双库状态矩阵 | 需 LLM 质量/成本/版本测试 |
| 迁移/回退 | 无新表,开关关即回退 | 需迁移/回灌/回滚方案;回退复杂 | 需要完整重建索引 |
| 长期维护 | 与现有 RAG 同栈 | 多一套图运维面;Community GPLv3/Cluster Enterprise | 研究型管线,调参和成本维护重 |

结论:当前瓶颈是实体覆盖与一跳桥接,不是图数据库的深链能力;本提案用
Postgres 伴表先验证增益,Neo4j/完整 GraphRAG 留在翻转条件成立后的 ADR。

## Risks / Trade-offs

- [实体抽取噪声/覆盖不足] → 先看覆盖率;低于下限不开启;邻居要求共享 ≥2
  实体;失败降级空路。
- [图扩展引入泛词噪声] → 沿用既有规范化与 `_ENTITY_MIN_SHARED`;配额截断;
  默认关;A/B 可回退。
- [额外 LLM 抽取成本] → 仅目标语料/评估显式开启;成本入既有
  `sys_llm_usage`;不改变上传主链路可用性。
- [查询延迟增加] → 一跳 join + 索引;配额上限;超时降级;记录 p50/p95。
- [租户/可见性越界] → 所有查询强制 tenant+datasource;复用文档可见范围;
  测试覆盖跨租户/跨数据源。
- [把 wiki 与实体图混为一谈] → 本变更不新增页面/UI,也不以实体图替代
  wiki;两者独立决策。

## Migration Plan

- 第一版无新表、无 Alembic 迁移;开关默认关,代码回退即恢复现状。
- 实体索引回填通过既有 enrich 端点/脚本对目标文档覆盖式重建;失败不阻断。
- 若后续加显式关系表,单独迁移并按 ADR-004 一次建全;不预建空表。

## Open Questions

- 实体抽取覆盖率下限取多少(建议先以 K8s/默认集实测决定,不在代码写死
  运行时阈值);
- 种子取融合前 5 还是向量+全文各前 5(用 B/C 消融决定);
- 邻居配额 20 是否足够(先用固定上限,评测后调);
- 是否需要在子块索引文本中加入实体别名(本变更暂不做,先验证陪伴表 +
  邻居路;若失败再单独提案,避免同时改 embedding 与检索)。

## References

- Microsoft GraphRAG 文档: <https://microsoft.github.io/graphrag/>
- Microsoft GraphRAG 成本说明:
  <https://techcommunity.microsoft.com/blog/azure-ai-foundry-blog/graphrag-costs-explained-what-you-need-to-know/4207978>
- Neo4j Cypher 概览:
  <https://neo4j.com/docs/cypher-manual/current/introduction/cypher-overview/>
- Neo4j 集群(Enterprise):
  <https://neo4j.com/docs/operations-manual/current/clustering/introduction/>
- Neo4j Community/Enterprise 许可:
  <https://github.com/neo4j/neo4j>
- PostgreSQL WITH/递归 CTE:
  <https://www.postgresql.org/docs/current/queries-with.html>

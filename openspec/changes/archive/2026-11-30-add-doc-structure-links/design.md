# Design: 文档结构图与链接一跳

## 数据模型

`rag.document_links(id, tenant_id, datasource_key, source_document_id,
source_parent_id, target_title, target_url, target_key, created_at)`:

- source_document_id/source_parent_id 带级联删除,链接随文档生命周期清理;
- target_key=标题或 URL slug 归一化(小写、去扩展名、去标点、英文复数
  尾 s);不预存 target_document_id,目标可在之后入库;
- source_parent_id 保留链接 provenance;同父块同 key 去重。

## 入库

`extract_document_links` 从父块 Markdown 提取 `[title](url)`;锚点链接和
空目标跳过。`_replace_document` 在所有块落库后写链接,上传/异步导入共用;
新文档即建图。存量用 `scripts/backfill_document_links.py` 扫描父块重建,
按租户/数据源幂等。

## 查询

只对复合问句且存在代词子句时启用链接桥接:取当前父块的源文档链接 →
按 target_key/标题匹配未覆盖目标文档 → 目标文档内向量召回父块 +
链接来源父块,最多各 1 个,替换尾部。无目标/失败原序返回。该门控避免
链接噪声影响同文档和单跳。

## 实测

- 文档链接回填:default/default 135 文档,1,175 条链接(71 源文档)。
- K8s top-12 + 文档内扩展:0.968/0.952,跨文档 0.920/0.880;加链接桥接
  后指标不变,故保留能力但不宣称增益。
- c_01 仍缺 Service#13/EndpointSlice#2:Service 链接的源父块不是 gold
  父块,需章节级/更深结构证据,当前不特判。

## 边界

链接提取只对 Markdown 文本层有效;扫描件走结构化块,链接提取同管线但不
保证。目标 key 碰撞/同名文档取首个匹配;链接图不是实体图,不替代实体
索引或 ADR-015 的图库选型。

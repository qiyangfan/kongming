# Tasks: add-doc-compound-multihop-recall

## 1. 测试先行

- [x] 1.1 纯函数测试:问号分句顺序、单句不触发、子问上限 3;
  原始前 3 保留、子问 RRF 补位、无子问身份切片、去重。
- [x] 1.2 回归测试:单句文档检索与旧路径一致;子问失败降级不影响原问。

## 2. 实现

- [x] 2.1 `split_compound_queries` / `merge_multihop_parent_ids` 纯函数。
- [x] 2.2 召回编排批量 embedding;原问完整路径,子问仅向量/全文;
  父块融合仍截 top-5。
- [x] 2.3 试跑响应新增 `query_decomposition`;主检索与试跑共用融合函数。

## 3. 验收

- [x] 3.1 K8s 63:0.807/0.635 → 0.862/0.762,跨文档 0.640/0.360 →
  0.740/0.600;单跳 1.000/1.000。
- [x] 3.2 默认 28:0.964/0.929 → 0.982/0.964;规模 74 保持 1.000/1.000。
- [x] 3.3 图/实体扩展对照低于本机制,保持默认关;无文档/租户特判。

## 4. 收口

- [x] 4.1 `make contracts` 生成产物;`make api-check` / `make spec-check`
  通过。
- [x] 4.2 回写 evals README、HANDOFF;`openspec validate --all --strict`
  通过后归档。

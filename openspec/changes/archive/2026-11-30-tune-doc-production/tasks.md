# Tasks: tune-doc-production

## 1. 参数测量

- [x] 1.1 K8s 63 题 top-5/8/10/12/15/20 逐档测量 Recall/full-hop。
- [x] 1.2 默认 28、规模 74 在 top-12 复跑;单跳/同文档不回退。

## 2. 实现

- [x] 2.1 父块窗口 `_PARENT_TOP_K` 5→12;试跑默认同步 12。
- [x] 2.2 agent `DOC_HINT_LIMIT` 8→12;更新注入/去重测试。
- [x] 2.3 文档导入默认开启;vision 未配置时扫描页失败关闭,文本页可用。
- [x] 2.4 更新 `.env.example`、ADR-016、README、HANDOFF。

## 3. 验收

- [x] 3.1 K8s 63:top-12 0.952/0.921,跨文档 0.880/0.800。
- [x] 3.2 默认 28:0.982/0.964;规模 74:1.000/1.000。
- [x] 3.3 五格式回归 5/5;导入默认开启后文本/扫描路径定向测试通过。

## 4. 收口

- [x] 4.1 `make api-check` / `make agent-check` / `make contracts` /
  `make spec-check` 全绿。
- [x] 4.2 `openspec validate --all --strict` 后归档;更新 HANDOFF 验收记录。

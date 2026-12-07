# 任务

## 1. 锚点具体性约束

- [x] 1.1 `entity_extract.is_bridgeable_anchor` 纯函数:排除日期、法规/标准编号、
  附件与条款编号、治理机构、角色词、市场基础设施与监管机构、无品牌前缀的类别
  泛称、规格/版本/纯数字;最小长度取 2(两字中文机构名必须放行)。
- [x] 1.2 桥接取种子时生效:`_fetch_seed_entities` 多取 3 倍再过滤截断,
  `neighbor_children` 的外部种子(标题主体)同样过滤;实体索引不改。
- [x] 1.3 单测 `tests/test_entity_anchor_specificity.py`(38 项);既有图测试夹具
  改用真实形态锚点名(单字名不再具代表性)。

## 2. 抽取并发

- [x] 2.1 配置项 `doc_entity_workers`(缺省 2)与 `doc_entity_parent_concurrency`
  (缺省 4)。
- [x] 2.2 `_collect_all_entity_rows`:父块并发(信号量),任一失败取消其余任务并
  抛原异常,汇总按父块序号排序保证行序确定。
- [x] 2.3 `main.py` 按 `doc_entity_workers` 起多个 worker(SKIP LOCKED 保证不重复
  领取),关闭时一并取消收割。
- [x] 2.4 单测:并发峰值与行序确定(`tests/test_entity_extract_parsing.py`)。

## 3. 失败策略

- [x] 3.1 `EntityExtractError` 增加 `retryable`;上游 4xx(除 429)标记为不可重试。
- [x] 3.2 作业层:不可重试错误直接落失败终态(不再重试 3 次)。
- [x] 3.3 `_json_dict` 容错解析:原样解析失败时截取最外层对象重试一次。
- [x] 3.4 单测:容错解析、畸形仍判失败、不可重试错误一次落终态。

## 4. 验证

- [x] 4.1 门禁:ruff format/check、pylint(10.00/10)、mypy(354 文件)、pyright(0)。
- [x] 4.2 吞吐复测:同步补抽 8 份巨潮公告(43 父块)77.8s ≈ 1.8 秒/父块;并发前
  同语料约 5.3 秒/父块(2,305 父块 / 3.4 小时),约 2.9 倍。
- [x] 4.3 桥接回归:企业公告题集图开 0.755/0.586(优化前 0.751/0.579,邻居路
  0.232 前 0.221);事故报告题集 0.911/0.821(图关 0.244/0.036),无回归。
- [x] 4.4 附带修正:`ntsb_eval.yaml` 2 处 gold 片段歧义(同一片段落在两个父块)
  扩成唯一形态,并把该语料纳入 `tests/test_eval_datasets.py` 唯一性守卫。
- [x] 4.5 归档:spec deltas sync 进 `openspec/specs/document-rag/spec.md`。

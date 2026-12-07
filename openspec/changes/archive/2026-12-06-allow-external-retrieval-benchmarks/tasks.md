# 任务

## 1. 评测器声明式自检

- [x] 1.1 抽 `evals/retrieval_dataset.py`:`expected_categories` / `min_macro_recall` /
  `check_dataset`,缺省值与现状一致(三类跳型、12/5 下限、0.5 坏档闸)。
- [x] 1.2 harness 改用共享自检,坏档闸下限读题集声明;删除硬编码
  `_REQUIRED_CATEGORIES`。
- [x] 1.3 `tests/test_eval_datasets.py` 改用共享自检(去掉重复判定),补声明子集、
  未声明仍要求三类、空声明非法、下限缺省与覆盖四组用例。

## 2. gold 片段唯一性

- [x] 2.1 `gold_parent_keys` 改为唯一命中,命中多个父块即抛错(与文档意图和
  既有单测口径一致)。
- [x] 2.2 补 `test_gold_ambiguous_snippet_raises`;既有 26 项评测相关单测全绿。

## 3. 外部基准转换

- [x] 3.1 新增 `evals/retrieval/prepare_multihop_rag.py`:固定地址 + sha256 校验、
  文档名带内容指纹、元数据成行、片段取整句或最长公共子串并要求唯一命中、
  跳型按 gold 父块分布判定、产物写仓库外。
- [x] 3.2 转换产物自检:609 文档 / 8,400 父块 / 40,746 子块;2,255 题可用
  (301 道 null 题剔除);抽样 300 题用 harness 同一映射函数全量校验 0 问题。

## 4. 验证与记录

- [x] 4.1 门禁子集:ruff format/check、pyright(0 error)、pytest(评测相关 26 项)、
  markdownlint、link_check、codespell、yamllint;API 全量 **2071 passed / 10 skipped**
  (较上一轮 +5,新增声明式自检 4 项与片段唯一性 1 项)。
- [x] 4.2 小批量试传(20 篇,2026-12-04):上传中位 2.95s/篇(外推 609 篇约
  33 分钟);抽取 223 次调用、prompt 145,432 / completion 28,610 tokens
  (均值 652/128)、平均 3,548ms、2 次 ERROR(0.9%)且作业重试后全部 DONE;
  20 篇 → 222 父块 / 1,070 子块 / 2,519 实体行,锚点角色齐备。按父块口径外推
  全语料 8,400 父块:约 5.5M prompt / 1.1M completion tokens,单 worker 串行
  约 8.3 小时。
- [x] 4.3 首轮外部基准评测(2026-12-05,609 篇全量索引,抽样 300 题):
  主线图开 0.486/0.190、图关 0.471/0.173(实体图 +1.5pp/+1.7pp);实验仓
  查询实体 join 关 0.486/0.190、开 0.480/0.187(entity 路逐路 0.071,净
  −0.6pp/−0.3pp)。题集已按基线声明 `min_macro_recall: 0.40`。
- [x] 4.4 归档:把 spec deltas sync 进 `openspec/specs/retrieval-eval/spec.md`。

## 实施记录

- 跳型自检抽成 `evals/retrieval_dataset.py` 纯函数,harness 与
  `tests/test_eval_datasets.py` 共用;原先两处各写一份判定(测试里还硬编码三类
  跳型),已收敛到一处。
- `gold_parent_keys` 由「取首个命中」改为「唯一命中否则非法」:文档写的是唯一,
  实现取首个,外部基准的片段由脚本生成,静默取首个会让 gold 指向任意父块。
- 转换脚本抽样不用 `random`:按 `sha256(seed+题号)` 排序取前 N 题,跨 Python
  版本结果稳定,也免掉伪随机生成器的安全告警。
- 试传在 dev 库留下专用数据源 `multihop` 与 20 篇文档;清理方式见
  `docs/HANDOFF.md` 对应条目。
- 未做:C-MTEB 接入(须子采样语料,与公开数字不可比);全量 609 篇抽取(约 8.3
  小时,待定规模后再跑)。

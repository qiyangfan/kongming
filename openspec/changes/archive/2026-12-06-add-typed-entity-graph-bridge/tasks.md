# Tasks: add-typed-entity-graph-bridge

## 1. 规格与迁移

- [x] 1.1 写 `specs/document-rag`、`specs/knowledge-qa`、`specs/runtime-usage-reporting`
  三个 delta(document-rag 新增四个需求、修订六个需求;恢复 `doc_entity` 归因)。
- [x] 1.2 新增迁移 0085:重建 `rag.document_chunk_entities`(含 `role` 列与角色
  CHECK)与 `rag.document_entity_jobs`;downgrade 回到 0084 形态。
- [x] 1.3 更新 ADR-015:记录收窄形态重新引入的结论、依据与「重开条件未触发」。

## 2. API 实现

- [x] 2.1 恢复 `entity_extract.py`:角色化抽取、法律后缀规范键、出站留痕与
  `build_doc_entity_extractor`;端口返回类型放宽为 `(名, 角色) | 名`。
- [x] 2.2 新增 `entity_jobs.py`:领取→覆盖式抽取→终态/重试(上限 3)。
- [x] 2.3 仓储:实体覆盖式落库(含角色)、锚点实体(角色 + 文档级出现上限)、
  跨文档邻居(角色加权)、标题主体桥、索引就绪、作业登记/领取/终态/回收、
  覆盖计数;删除已无调用方的查询实体 join 方法。
- [x] 2.4 编排:上传/导入同事务登记作业、就绪门禁、触发条件、邻居保名、
  父块窗口 20、参数固化为常量;查询实体只作触发判定,不进候选池。
- [x] 2.5 召回叶子:三路等权 RRF、邻居路逐路展示、实体图状态结构(去 `switch`)。
- [x] 2.6 端口/配置/端点/主进程:`EntityGraphPort`、抽取出站配置与 fail-closed、
  补抽端点(清排队作业)、试跑字段(含锚点名与桥接文档名)、worker 与启动回收。
- [x] 2.7 存量回填脚本 `scripts/enqueue_entity_jobs.py`(幂等登记作业)。

## 3. Agent 实现

- [x] 3.1 `citations.py`:文档级别名归一(文档名/标题/`§` 形态),与负向引用
  剥离并存(三方合并)。
- [x] 3.2 `nodes.py`:单轮原问检索、来源上限 20、来源行带来源标识、同主体候选
  文档下发;同主体解析拆到 `doc_subject.py`。
- [x] 3.3 `doc_prompt.py`/`doc_plan.py`:枚举纪律与来源上限口径。

## 4. 测试

- [x] 4.1 恢复实体图与实体召回测试,夹具改用 `tests/doc_helpers`;删除查询实体
  join 用例,改为词法兜底与就绪门禁的双过滤断言。
- [x] 4.2 新增抽取作业测试(登记/就绪门禁/失败重试终态/手动补抽清作业)。
- [x] 4.3 `conftest` 截断清单补作业表。
- [x] 4.4 Agent 侧引用别名与单轮原问测试(三方合并保留负向剥离用例)。

## 5. 契约、评测与文档

- [x] 5.1 重新导出 `contracts/openapi.json` 与前端类型(补抽端点与
  `entity_graph`/`paths.neighbor` 回归;`switch` 字段移除;试跑 `parent_top_k`
  缺省 20);二次导出无漂移。
- [x] 5.2 纳入 NTSB 公开语料(38 篇 + `NOTICE.txt`)与 `ntsb_eval.yaml`
  (28 题、top_k=20、default 数据源);`evals/README.md` 增机制节并标注历史消融
  只适用于原机制;公司内部语料不入库。
- [x] 5.3 更新 `.env.example`(抽取出站配置)、`README.md`(doc_entity 归因)、
  `docs/HANDOFF.md`、`docs/roadmap.md`。

## 6. 验证

- [x] 6.1 api/agent 静态与测试门禁按子集执行通过:ruff format/check、pylint、
  mypy、pyright、lint-imports、deptry、alembic 单头、pytest;覆盖率阈值与
  knip 未跑(本机 pnpm 不可用)。
- [x] 6.2 全仓无查询实体 join 残留(`recall_children_by_entities`、实体配额、
  图部署开关、查询侧 IDF 参数均已删除)。
- [x] 6.3 检索评测(主线,2026-12-04):NTSB 28 题 @20 图开 0.923/0.857
  (跨文档 0.936/0.885,逐路 neighbor 0.905 / vector 0.244 / fulltext 0.095),
  图关(`KM_DOC_ENTITY_ENABLED=false`)0.256/0.036;K8s 63 题 1.000/1.000、
  默认 28 题 0.982/0.964 无回归(默认语料索引补抽后门禁已激活,邻居路逐路 0.000)。
- [x] 6.4 答案级验收(主线,2026-12-04):NTSB 28 题 28/28 通过、gold 76/76
  (单轮采样,不承诺逐次复现)。
- [x] 6.5 查询实体 join 复测(实验仓,2026-12-04,同索引关/开对跑):三套题集
  逐项相同,该路逐路 Recall 0.000/0.013/0.036,判据未过,维持不恢复。
- [x] 6.6 第二语料复核(2026-12-05,MultiHop-RAG 300 题 @20,同索引):关
  0.486/0.190、开 0.480/0.187,判据仍未过,维持不恢复。

## 实施记录

- 机制与实验仓一致,差异只在主线化收口:质量参数固化为常量(父块 20、
  seed 5、锚点 8、邻居配额 200、覆盖门槛 0.3、锚点文档级上限 0.25)、RRF 回到
  三路等权(实验仓加权仅因查询实体路空转)、去掉实体图部署开关与 `switch`
  观测字段、删除查询实体 join 死代码。
- 门禁过程修:`_collect_entity_rows`/`_recall_paths` 拆助手以过 pylint
  `too-many-locals`;`nodes.py` 拆 `doc_subject.py` 以过 `too-many-lines`;
  `ntsb_eval.yaml` 按仓库 YAML 缩进风格重排(yamllint 净)。
- 未做:答案级验收脚本与公司内部语料不进主线。

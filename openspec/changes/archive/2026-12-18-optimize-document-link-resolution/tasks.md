# Tasks

## 1. 锁定现有链接行为

- [x] 1.1 为弱画像图回退补充多个目标最高词面证据、同分决胜测试；验证无父块时原父块序保留且链接未应用，读取异常时回退原序且无计划；运行 `cd apps/api && uv run pytest tests/test_doc_profiles.py -k entity_link` 和 `make api-check`。

## 2. 分离链接解析用例

- [x] 2.1 新建 `documents_link_resolution.py`，以 `DocumentLinkRepository` `Protocol` 描述仓储操作，迁移异步协调并由 `documents_service.py` 调用；验证 `cd apps/api && uv run pyright`、实体链接定向测试和 `make api-check` 通过。

## 3. 批量读取图候选父块

- [x] 3.1 先解析并去重图候选文档，再一次批量读取未缓存父块；增加调用计数、异常与空候选测试，验证候选数增加时图目标父块读取仍为一次，且结果、顺序与失败回退不变；验证 `cd apps/api && uv run pytest tests/test_doc_profiles.py -k entity_link` 和 `make api-check` 通过。

## 4. 检索路径集成验证

- [x] 4.1 验证主检索与试跑仍共用同一解析结果，运行 `cd apps/api && uv run pytest tests/test_doc_profiles.py tests/test_doc_retrieval_probe.py tests/test_doc_entity_recall.py`、`make api-check` 与 `make spec-check`。

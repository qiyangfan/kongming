# Design

## Context

双面自 integrate-liannu-v2 起以 `Engine.check`/`Engine.guard`/`Policy` 消费 liannu,默认 shadow(内置 SQLGlot 权威,引擎对拍观测)。3.0.0 升级后判定报告契约(report/policy 2.0.0)与冻结语料逐字节不变,但 guard 计划契约(plan/1)相对 2.0 变了形态:`status` 字段移除,改由 `plan_version`/`sql`/`params`/`sql_digest`/`policy_digest` 承载;且 3.0.0 Python 门面存在发布缺陷(见 Decisions 1)。

## Goals / Non-Goals

**Goals:**

- 3.0.0 基座在双面门禁全绿落稳。
- guard 计划消费面适配 plan/1,并以真引擎契约测试封住 Fake 注入的盲区。
- 判定权威切换到安全引擎(primary),内置路径保留为降级回退,完成「接入」本体。

**Non-Goals:**

- 见 proposal Non-goals(列级权限产品化、产线接管、多方言、理解面接入、上游发布均不在本变更)。

## Decisions

1. **门面缺陷兼容以形态判据承载,不锁死上游版本。** 实测:3.0.0 wheel 的 `Engine.guard` 成功路径误抛 `BlockedError`,计划挂在异常 `.report` 上(判据 `status=="execute"` 过期;拒绝路径正常;CLI/Rust/Node 不受影响)。闸层判据改为「解析结果含 `verdict` 即拒绝、`plan_version=="plan/1"` 即通过」——同时覆盖缺陷形态(异常携带)与修复形态(直接返回),上游 3.0.1 发布并升 pin 后,兼容分支自然休眠,届时随升 pin 变更移除并简化为直返判据。上游修复已在连弩仓完成(门面判据 + `python/tests/test_guard.py` 回归,干净树 2158 全绿),发布待授权。
2. **真引擎契约测试入套件。** 既有引擎模式测试全部经 Fake 注入,序列化契约漂移(Fake 手写报告)测不到——本次缺陷正由此漏网。新增真 wheel 冒烟用例:guard 产物必为 plan/1 形态、`ds_N` 参数名序列正确;门面两种形态均接受,契约(而非门面实现)被钉住。
3. **切主满足 067 前置校验。** spec「安全引擎切主前置校验」要求清单一致而非仅不一致计数归零;本仓清单单一权威源在 `sqlfw/liannu_policy.py`,引擎侧策略文档由同一组常量构造(对象恒等断言锁定,`test_reserved_single_source.py`),清单一致为构造级满足,不依赖运行期计数。CTE 别名保留名缺口由既有垫片(`_preserve_reserved_aliases`)在主模式补跑内置保留表检查。
4. **判定权威切换为默认配置变更,不改判定语义。** 双面基线回放与影子对拍门禁证明引擎与内置判定一致;主模式已有完整行为测试(权威/请求级降级/启动降级/字节一致改写)。shadow 观测形态保留为配置选项,`.env.example` 登记切换方式。
5. **datascope 产线不动。** 引擎计划仅作可注入性前置闸,最终 SQL 与 `km_ds_N` 参数仍由 SQLGlot 改写器生成(沿用 integrate-liannu-v2 决策 4);参数数量一致性由校验器断言(`ds_N` 计数 = 范围值个数),主/内置产物逐字节一致由既有测试锁定。

## Risks / Trade-offs

- [引擎权威后,引擎与内置的差异直接成为执行语义] → 判定一致由冻结基线回放门禁与语料证据承载;降级路径保留(引擎缺失/自检失败/请求级异常三级降级,全部告警留痕不阻断)。
- [门面缺陷兼容分支是过渡形态] → 以真引擎契约测试与上游 CHANGELOG 双向登记;3.0.1 升 pin 时移除,不留永久补丁。
- [默认 primary 使测试环境依赖真 wheel] → liannu 是双面硬依赖,wheel 必在环境内;真引擎用例同时充当环境装配冒烟。

## Migration Plan

测试先行(plan/1 契约与默认模式钉子先红)→ 适配与翻转(绿)→ 双面全量门禁 + 手工冒烟(`self_check`、pg_sleep BLOCKED、guard 计划形态)→ 上游 3.0.1 发布授权后升 pin 移除兼容分支。回滚 = 恢复双面默认 shadow(配置级,无需回滚代码)。

## Open Questions

- liannu 3.0.1 发布授权(须 owner;发布后孔明升 pin)。

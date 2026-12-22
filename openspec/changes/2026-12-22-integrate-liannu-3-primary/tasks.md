# Tasks

## 1. 基座升级与缺陷甄别

- [x] 1.1 双面 pin `liannu==2.0.0` → `liannu==3.0.0`,uv.lock 同步;基座冒烟(self_check/pg_sleep BLOCKED)通过
- [x] 1.2 双面全量门禁(api/agent)在 3.0.0 上跑绿,锁文件仅 liannu 变化;判定与改写基线回放零漂移
- [x] 1.3 甄别出 liannu 3.0.0 Python 门面 guard 缺陷(status 判据过期,成功路径误抛 BlockedError);上游连弩仓修复 + 门面回归测试(干净 worktree 全量 python 套件 2158 绿)+ CHANGELOG 登记;发布待 owner 授权

## 2. plan/1 计划契约适配(测试先行)

- [x] 2.1 失败测试:计划校验器接受 plan/1、拒绝报告与畸形形态各归其径;门面缺陷形态(异常携带计划)不得误判拒绝或降级;真引擎契约冒烟
- [x] 2.2 `sqlfw/guard.py` 校验器与闸层适配 plan/1(判据 `plan_version`,缺陷形态兼容),相关套件转绿

## 3. 判定权威切换(测试先行)

- [x] 3.1 失败测试:双面默认模式钉子(DEFAULT_MODE 与 Settings 默认 = primary)
- [x] 3.2 双面默认切 primary:`config.py`/`settings.py`/`.env.example`/模块默认同步,过期「2.0」文案清理;sqlfw/datascope/internal-execute 与 agent sqlguard 套件绿
- [x] 3.3 agent 面全量门禁绿(api 面见 4.2)

## 4. 收口

- [x] 4.1 spec deltas(sql-execution/datascope)通过 `openspec validate --strict`(全量 `--all --strict` 64/64 绿);HANDOFF 现值更新
- [x] 4.2 双面全量门禁终跑绿(api 2202 passed/10 skipped 覆盖率 78.59%、agent 886 passed 覆盖率 88.10%;contracts-check 零漂移)
- [x] 4.3 评审循环(ai-code-review)完成:修 4 处 pyright、1 处 ruff format、2 处 Fake 版本标签与 1 处过期 docstring;无遗留缺陷
- [x] 4.4 后续项登记:liannu 3.0.1 发布授权后升 pin 并移除门面缺陷兼容分支;列级权限产品化、理解面接入(advisory/profile/workload)、agent selfheal findings 喂回(评估后暂缓:无失败证据,评估先行)立项候选

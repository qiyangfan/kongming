# Proposal

## Why

前端 lint 门禁与构建期编译器脱节。两个前端自 stack-refresh 2026-10 批③起在构建期
启用 React Compiler 1.0(`react({ compiler: true })`),编译器按 Rules of React 的
合同做自动记忆化;而 lint 锁在 eslint-plugin-react-hooks 5.2.0(web)/5.1.0(admin),
预置只有 rules-of-hooks 与 exhaustive-deps 两条,渲染期纯度、ref 所有权、setState
位置等编译器赖以成立的约束没有静态门禁。插件 7.x 把这套 Compiler 系诊断并入
`recommended`,正好补齐同源缺口:lint 报出的点就是构建期编译器静默放弃优化的点。

版本兼容也已脱节:5.2.0 的 peer 范围只声明到 ESLint 9,主仓已升 ESLint 10.15,
现组合不受官方支持(安装期即有 peer 告警);插件自 7.1.0 起才支持 ESLint 10。
dependabot #35(web → 7.1.0)曾因 web 31 条编译级违规被回退,欠账需专项清偿;
admin 停在 5.1.0 且从未在 7.x 下测过(实测另有 15 条)。

升级基线实测(隔离工作树,7.1.1,官方 recommended 全量启用):两前端合计
46 条违规、23 个文件,按规则 refs 25 / set-state-in-effect 14 / immutability 5 /
use-memo 1 / globals 1。逐点归因与修法见 design.md。

## What Changes

- 两前端 `eslint-plugin-react-hooks` → `^7.1.0`(锁文件落 7.1.1;7.1.1 补回 7.1.0
  误删的 component-hook-factories 兼容规则)。预置取官方 `recommended`(16 条,
  其中 Compiler 系 12 条按 error 生效);`recommended-latest` 仅多一条试验性
  void-use-memo,不采纳。eslint.config.js 维持手动注册插件 + 展开
  `configs.recommended.rules` 的形态,升级后新规则自动生效,零配置膨胀。
- 46 条违规全部以代码修复清零,不新增任何规则关闭或 eslint-disable 注释。四类修法:
  1. 渲染期 ref 赋值(最新闭包惯用法)→ 赋值挪入每渲染 effect,同组件声明序保证
     赋值 effect 先于消费 effect,语义等价;
  2. 跨 hook/跨组件借用 ref 的 `.current` 读写 → 所有权封装:所属 hook 暴露
     意图级函数,消费方不再触碰 `.current`;
  3. set-state-in-effect → 渲染期派生为主,四个已核实子形态(参数守卫/页码钳制/
     对话框回填/数据联动)逐点改造;
  4. 局部等价改写:`window.location.href = x` → `window.location.assign(x)`、
     useMemo 非内联函数内联化、测试 harness 的模块变量赋值挪入 effect。
- 行为兼容约束:用户可见行为不变;聊天流、语音通话、流式轮次、文件上传四个
  高风险面以既有单测与构建冒烟验证。

## Capabilities

无新增也无修改的能力需求:纯前端工具链与实现层修复,`specs/` 无 deltas
(`.openspec.yaml` 声明 `skip_specs: true`)。

## Impact

- apps/web、apps/admin:package.json 与 pnpm-lock.yaml、eslint.config.js 注释、
  src 下 23 个违规文件。
- 无后端、契约、数据库、部署面影响。CI 现有前端门禁沿用,通过标准提高为
  新规则全量启用下零违规零告警;admin-check 不在 `make check` 聚合内,
  任务清单单独执行。
- 风险集中在前端运行时行为(ref 写时机、setState 派生化),由任务清单的
  分组验证与冒烟覆盖。

## Non-goals

- 不采纳 `recommended-latest` 试验集(void-use-memo),不预启 Compiler 未稳定规则。
- 不动既有 exhaustive-deps 豁免注释(是否清理另行评估)。
- packages/ui 未接入 react-hooks 插件,维持现状,不在本变更扩围。
- 不改 React Compiler 构建开关、测试结构、e2e 与构建产物形态。
- 不动 eslint 核心与其他插件版本(与 dependabot 日常升级分流)。

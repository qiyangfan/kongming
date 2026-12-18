# Design

## Context

- 两个前端同一 lint 底座:ESLint 10.15 flat config、typescript-eslint 8.73、
  React 19.3、`react({ compiler: true })` 构建期 React Compiler 1.0;
  eslint.config.js 以「手动注册插件 + 展开 `reactHooks.configs.recommended.rules`」
  方式接入本插件(不使用官方 flat 预置对象本身)。
- 5.2.0 的 recommended 仅 rules-of-hooks(error)+ exhaustive-deps(warn)。
  7.1.1 的 recommended 扩为 16 条,新增 14 条:
  static-components/use-memo/preserve-manual-memoization/immutability/globals/
  refs/set-state-in-effect/error-boundaries/purity/set-state-in-render/config/gating
  (error),incompatible-library/unsupported-syntax(warn)。
  `recommended-latest` 只比 recommended 多 void-use-memo(试验性)。
- 现行 lint 基线两 app 均 0 error 0 warning(既有 exhaustive-deps 豁免全部走
  行内注释,无存活告警),升级后门禁可以定为「零违规零告警」。
- 实测违规清单见下文「冻结基线」,由隔离工作树 7.1.1 全量 eslint 产出,
  本文档为唯一对照口径。

## Goals / Non-Goals

**Goals:**

- 两前端 react-hooks 插件升 ^7.1.0(锁 7.1.1),lint 在官方 recommended 下
  零违规零告警,typecheck/test/build 全绿,用户可见行为不变。
- 46 条违规全部代码修复,不新增规则关闭、不新增 eslint-disable。

**Non-Goals:**

- 不采纳 recommended-latest;不动 React Compiler 构建开关;不动既有
  exhaustive-deps 豁免;packages/ui 不接入本插件;eslint 核心与其他插件不动。

## Decisions

### D1 预置与配置形态:维持展开 `configs.recommended.rules`

- 官方 recommended 即本仓目标口径:severity 全由官方预置决定,后续小版本
  新规则自动跟随,不逐条手写。
- `recommended-latest` 是 bleeding-edge 出口(void-use-memo),按「门禁取稳定集」
  不采纳;需要试新规则时单条显式开启再评估。
- 不切 `configs.flat.recommended`:仓库 flat config 是单块结构、插件统一注册,
  展开 `.rules` 是最小 diff,7.1.1 继续支持该导出。

### D2 版本锚点:^7.1.0,锁文件落 7.1.1

7.1.0 曾误删 component-hook-factories 规则(配置引用会直接报错),7.1.1 补回
空实现兼容;本仓配置未引用该规则,两者均可运行,取最新版。

### D3 refs(25 条)按两个子形态修

- **A1 渲染期赋值的最新闭包 ref(13 条)**:web streaming-turn.tsx:45/47/49/51、
  ChatPage.tsx:47/49/51、use-voice-call-page.ts:21、use-voice-call.ts:320;
  admin ConnectorsPage.tsx:41/43/45/47。惯用法本身正确(注释已写明防陈旧捕获
  意图),问题只在赋值时机——修法:赋值包进无依赖数组的 `useEffect`(每渲染
  执行),置于消费 effect 之前,语义等价(调用点全在事件/异步回调,读的是
  `.current` 快照,不依赖 commit 前可见性)。
  不用 `useEffectEvent` 全面替换:这些 ref 的调用点在流式/网络异步回调(任意
  闭包),插件自 6.1 起禁止从任意闭包调用 useEffectEvent 函数,不适用;且
  赋值挪 effect 是机械等价改造,风险低于换 API。
- **A2 跨 hook/跨组件借用 ref 读写(12 条)**:web use-chat-stream.ts:250/273/
  305/315/316/319(工厂函数收 ref + 渲染期读 `tenantRef.current`/`dsRef.current`
  传参)、ChatPage.tsx:114(handler 写 `stream.forceBottomRef`,与 immutability
  :117 同点位);admin rag-page-upload.tsx:171 ×4/173(`props.fileRef.current?.click()`)。
  编译器视角「借来的 ref 不可触碰」,所有权应留在所属 hook 内——修法:意图级
  封装。useChatStream/useVoiceCall 暴露 `setTraceId()`/`markForceBottom()` 等
  setter,消费方(handler/对话框)改调 setter;useChatStream 的工厂函数从
  收 ref 改收 getter(惰性取值,事件期读取合法);`makeReplayControls` 的
  tenant/ds 直接传响应式值,不再渲染期读 ref;上传组件由所属 hook 暴露
  `pickFile()`,组件不再摸 `props.fileRef`。

### D4 set-state-in-effect(14 条)按三个子形态修,渲染期派生为主

- **B1 参数守卫派生化(2 条)**:web OAuthCallback.tsx:26、admin OAuthCallback.tsx:23
  (异步流程前的同步 setError)。修法:非法参数态渲染期推导
  (`invalid = !provider || !code || !state`),错误分支由派生值渲染;
  异步失败 setError 留在 .catch(异步位置,合规)。called.current 一次性消费
  守卫与 StrictMode 双挂载语义维持不变。
- **B2 对话框回填与数据联动(7 条)**:session-sidebar.tsx:205、
  assistant-feedback.tsx:158(打开时回填表单 → 初始值化 + key 重挂载,消灭
  effect);chart-view.tsx:46(数据指纹联动 setActiveType → 渲染期 prev 调整,
  保留「无关重渲染不误重置」注释语义,若规则不接受该形态则降级为指纹 key
  重挂载);memory-page-sections.tsx:133(草稿随服务端重置 → 用户编辑态与
  服务端值分离派生);RagPage.tsx:157(下拉缺省对齐筛选 → 渲染期派生默认值);
  use-voice-call-page.ts:100(failure→置灰 → 渲染期派生 disabled 判定)。
- **B3 页码钳制(5 条)**:TasksPage.tsx:34、ReportsPage.tsx:39、
  DatasourcesPage.tsx:55、RagPage.tsx:165、use-usage-page-state.ts:66
  (同形态 `page > totalPages → setPage`)。修法:渲染期派生有效页
  (`effectivePage = Math.min(page, totalPages)`),分页器与查询键用派生值,
  effect 撤除;保留原注释中「末页清空后无入口返回」的动机说明。
  use-usage-page-state 另有「筛选 onChange 已同步归 1」的防双发论证,
  实施时复核该论证在派生化后是否仍成立并改写注释。

### D5 immutability(5 条)、use-memo(1 条)、globals(1 条)

- immutability:ChatPage.tsx:109/117、use-chat-session.ts:103/118 是 A2 同根
  (借用 ref 写),随封装收编;Login.tsx:25 `window.location.href = url` 改
  `window.location.assign(url)`(语义等价的方法调用,规则认可)。
- use-memo:chart-view-impl.tsx:110 `useMemo(chartPalette, [])` 改内联箭头。
- globals:voice-call-ui.test.tsx:221 测试 harness 渲染期给模块级 capturedOnTurn
  赋值 → 挪入 `useEffect`(渲染纯性在 StrictMode 下也真正成立,驱动语义不变)。

### D6 政策:不关任何新规则

46 条均已核实存在干净修法;关规则会把与构建期编译器同源的诊断变成盲区。
实施中若个别点确无干净修法,按任务清单的受阻口径停下上报,不私自压规则、
不加 disable。

### D7 admin 纳入范围

同底座(ESLint 10.15/React 19.3)、同 lint 形态,只升 web 会让同仓两个前端的
规则集分叉;admin 实测 15 条与 web 同类,修法直接复用。admin-check 不在
`make check` 聚合内,验证单独跑。

## Risks / Trade-offs

- **ref 写时机 commit 前移到 effect 期**:同组件内 effect 按声明序执行,
  赋值 effect 排在消费 effect 之前即可保序;跨组件读点全在事件/异步回调,
  无 commit 前读取路径。风险集中在声明序错排,由逐文件自审查与既有单测兜底。
- **派生化改变 state 更新时机**(B 类):页码钳制/对话框回填/草稿重置均有
  交互语义,由既有单测(web 257、admin 各自套件)覆盖;高风险面
  (use-chat-stream、use-chat-session、streaming-turn、use-voice-call*、
  rag-page-upload)实施时逐文件跑对应测试 + 全量构建冒烟。
- **渲染期 prev 调整形态(chart-view)**:规则对「渲染期 setState」的官方
  调整模式接受度需实测,已备指纹 key 重挂载降级路径(D4-B2)。
- **lint 耗时**:7.1 对非 React 文件跳过编译,门禁耗时预期持平或下降,无风险。

## 冻结基线(46 条,唯一对照口径)

- refs(25):web streaming-turn.tsx:45/47/49/51(A1)、ChatPage.tsx:47/49/51(A1)、
  ChatPage.tsx:114(A2)、use-chat-stream.ts:250/273/305/315/316/319(A2)、
  use-voice-call-page.ts:21(A1)、use-voice-call.ts:320(A1);
  admin ConnectorsPage.tsx:41/43/45/47(A1)、rag-page-upload.tsx:171 ×4/173(A2)
- set-state-in-effect(14):web assistant-feedback.tsx:158(B2)、chart-view.tsx:46(B2)、
  session-sidebar.tsx:205(B2)、OAuthCallback.tsx:26(B1)、ReportsPage.tsx:39(B3)、
  TasksPage.tsx:34(B3)、use-voice-call-page.ts:100(B2)、memory-page-sections.tsx:133(B2);
  admin DatasourcesPage.tsx:55(B3)、OAuthCallback.tsx:23(B1)、QualityPage.tsx:66(B2)、
  RagPage.tsx:157(B2)/165(B3)、use-usage-page-state.ts:66(B3)
- immutability(5):web ChatPage.tsx:109/117(C=A2)、Login.tsx:25(D5)、
  use-chat-session.ts:103/118(C=A2)
- use-memo(1):web chart-view-impl.tsx:110(D5)
- globals(1):web voice-call-ui.test.tsx:221(D5)

admin QualityPage.tsx:66 未逐行核读,按 B2 归类,实施时先确认形态再动手。

## 实施修正(apply 阶段实测修正,以本节为实现对照口径)

- **refs 工厂改子 hook(替代 D3 的 getter 预案)**:「工厂收 getter」被规则实证
  否决——读 ref 的闭包传入渲染期调用的普通函数同样旗标;接受形态是 `use*` 命名的
  子 hook(编译器可跨 hook 分析,非压制规则):makeOriginGuard/makeFinalizeOk/
  makeStopTurn → useOriginGuard/useFinalizeOk/useStopTurn(原签名原实现),
  makeSubmit/makeReplayControls/makeContextResetters → useStreamSubmit/
  useStreamReplay/useStreamResetters。
- **useStreamReplay 守卫基准**:tenant/ds 改为事件期读 ref(与 submit 同口径),
  撤渲染期读;ChatCtx 未加响应式字段(D3 的「改传响应式值」不采用)。
- **消费方形态**:intent 函数经解构为本地绑定后调用;渲染期对象属性访问
  (`stream.markForceBottom`/`scroll.followBottom`)会被 refs 规则旗标,
  ChatPage 据此解构消费,会话域 scroll 参数收窄为 Pick。
- **rag-page-upload**:fileRef 下沉至组件自身(隐藏 input 所在作用域自建自用),
  跨组件借用消失,不再暴露 pickFile()。
- **B3 页码钳制为两查询形态**:「派生值进查询键」单查询存在「键↔total」循环振荡
  (total 来自当前键响应、键又依赖 total);实施为原始页键主查询(稳定)+
  钳制页补拉查询(enabled 仅钳制期),展示/加载态取 clamped 分支,行为与原
  effect 版逐位对齐。use-usage-page-state 与 QualityPage 的空页回退变体同法
  (钳回 ceil(total/size) 末有效页,替代逐页回退)。
- **渲染期调整形态可用**:set-state-in-render 规则实测接受 React 官方「props
  变化渲染期调整」形态——chart-view(信号元组比对)与 memory-page-sections
  (数据引用比对)采用之;D4 备好的指纹 key 重挂载降级未动用(会破坏
  「主题重挂不丢用户选择」的提升语义)。

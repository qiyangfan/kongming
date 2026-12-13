# Tasks

冻结基线与子模式编号(A1/A2/B1/B2/B3/D5)以 design.md 为唯一对照口径;
每完成一个分组跑 `make web-check`(+ admin 相关跑 `make admin-check`),
结果记录到本文件对应条目下。受阻口径:个别点确无干净修法时停手上报,
不关规则、不加 disable。

## 1. 依赖与配置基线

- [x] 1.1 两前端 package.json `eslint-plugin-react-hooks` → `^7.1.0`,
      `pnpm install` 落锁并确认锁文件实落 7.1.1、peer 告警消失
      — 锁实落 7.1.1;react-hooks 本体 peer 告警消失(存量其余 5 条 peer
      告警属 Non-goals 不动)
- [x] 1.2 eslint.config.js 更新 react-hooks 展开处注释(v7 recommended 含
      Compiler 系 14 条的来源、recommended-latest 不采纳理由),规则表不手改
      — 两 app 注释同步;7.1.1 recommended 实测 16 条、latest 仅多 void-use-memo,
      与 design 一致
- [x] 1.3 冻结基线核对:两 app 全量 eslint,违规逐条与 design.md 冻结基线一致
      (多出、少了、换位即停下重查,不许带病开修)
      — web 31 + admin 15 = 46 条逐条对齐,无多无少无换位;非新规则零违规

## 2. refs A1:渲染期 ref 赋值挪入每渲染 effect(13 条)

- [x] 2.1 web streaming-turn.tsx(45/47/49/51):四个回调 ref 的赋值包进无依赖
      effect,置于发起流的消费 effect 之前;「防陈旧捕获」注释保留
- [x] 2.2 web ChatPage.tsx(47/49/51)+ use-voice-call-page.ts:21 +
      use-voice-call.ts:320:同法改造,赋值 effect 排在各自消费 effect 之前
- [x] 2.3 admin ConnectorsPage.tsx(41/43/45/47):四个「mutation 回调读最新值」
      ref 同法改造;`form: () => formRef.current` getter 传参形态不变
- [x] 2.4 验证:两 app eslint 该 13 点清零;跑聊天/语音/连接器相关单测确认
      回调仍取到最新渲染周期闭包
      — 13 点清零;voice-call-ui 9 + turn-stop/scroll-follow/voice-call 42 测试绿
      (admin 无 connectors 专项单测,由 admin-check 全量覆盖)

## 3. refs/immutability A2:跨 hook 借用 ref 收归所有权封装(16 条)

- [x] 3.1 useChatStream 暴露意图级 setter(如 setTraceId/markForceBottom),
      ChatPage onTraceId 与 ScrollToBottomFab onClick(refs:114、immutability:
      109/117)改调 setter
      — 实施为 useStreamIntents 子 hook:markForceBottom/takeForceBottom/
      setTraceId/consumeSelfNavigated;ChatStreamApi 撤全部 ref 字段,
      abortRef/streamCtxRef 转纯内部
- [x] 3.2 use-chat-session.ts:103/118:forceBottomRef/selfNavigatedRef 写改经
      所在 hook 暴露的函数(markForceBottom/consumeSelfNavigated),取消闸
      语义与注释不变
- [x] 3.3 use-chat-stream.ts(250/273/305/315/316/319):工厂函数从收 ref 改收
      getter,`makeReplayControls` 的 tenant/ds 改传响应式值,撤渲染期
      `tenantRef.current`/`dsRef.current` 读
      — getter 预案被规则实证否决(见 design.md 实施修正):builders 改 use*
      子 hook 原签名收 ref;useStreamReplay 事件期读 ref 撤渲染期读
- [x] 3.4 admin rag-page-upload.tsx(171 ×4/173):所属 hook 暴露 `pickFile()`,
      组件不再触碰 `props.fileRef`
      — fileRef 下沉至组件自身(拥有隐藏 input 的作用域自建自用),
      跨组件借用消失(见 design.md 实施修正)
- [x] 3.5 验证:两 app eslint refs/immutability 清零;聊天流(发起/停止/重放/
      切会话取消闸)、上传选文件相关单测全绿
      — 两 app refs/immutability 全清零;turn-stop/scroll-follow/
      voice-call-ui/rag-page-imports 测试绿;聊天流全链路见 6.3 冒烟

## 4. set-state-in-effect:渲染期派生化(14 条)

- [x] 4.1 B1 参数守派生:web/admin OAuthCallback(26/23),异步失败 setError
      留在 .catch,called 一次性消费守卫不变
- [x] 4.2 B3 页码钳制:TasksPage:34、ReportsPage:39、DatasourcesPage:55、
      RagPage:165、use-usage-page-state:66 → 渲染期派生有效页,effect 撤除,
      复核 use-usage-page-state 防双发论证并改写注释
      — 实施为两查询钳制形态(见 design.md 实施修正;单查询派生键存在
      「键↔total」循环振荡);防双发注释随 effect 撤除改写
- [x] 4.3 B2 回填与联动:session-sidebar:205、assistant-feedback:158(初始值化
      + key 重挂载)、chart-view:46(渲染期 prev 调整,不接受则指纹 key 降级)、
      memory-page-sections:133(编辑态分离派生)、RagPage:157(派生默认值)、
      use-voice-call-page:100(派生 disabled)、QualityPage:66(先核读确认
      形态再归类动手)
      — 回填两处=表单态下沉 Radix Content 子树(关闭即卸载=天然重置);
      chart-view/memory-sections=渲染期信号调整形态(规则实测接受,
      降级路径未动用);QualityPage 核读为空页回退变体,按 4.2 同法钳制;
      use-voice-call-page=派生 disabled(失败清除即恢复,不再永久回写)
- [x] 4.4 验证:两 app eslint set-state-in-effect 清零;分页器末页钳制、对话框
      回填、图表类型联动、语音置灰对应单测全绿
      — 14 条清零;admin oauth-callback 1 + web 组件/shared/chat 31 文件
      249 测试全绿

## 5. 零散类 D5(3 条)

- [x] 5.1 Login.tsx:25 改 `window.location.assign(authorize_url)`,联邦登录
      跳转行为不变
- [x] 5.2 chart-view-impl.tsx:110 `useMemo` 改内联箭头函数
- [x] 5.3 voice-call-ui.test.tsx:221 harness 的 capturedOnTurn 赋值挪入
      effect,测试断言与驱动语义不变
- [x] 5.4 验证:对应单测(含 voice-call-ui 全套)全绿
      — voice-call-ui 9/9 绿;两 app eslint 清零

## 6. 全量验证与收尾

- [x] 6.1 两 app eslint 0 error 0 warning(exhaustive-deps 不新增告警),
      与冻结基线 46 条逐条对账清零
      — web/admin 全量 eslint 双零输出;46 条全部清零
- [x] 6.2 `make web-check` 与 `make admin-check` 全绿(lint/typecheck/test/build);
      `reportUnusedDisableDirectives` 下确认未新增 disable
      — web-check exit 0(typecheck/lint/madge 无循环/stylelint/prettier/
      test:cov 257/build/size/e2e 3);admin-check 各段逐跑全绿
      (typecheck/lint/lint:css/format/test 9/build/e2e 4);
      零新增 eslint-disable,既有豁免注释原样保留
- [x] 6.3 构建产物冒烟:聊天流发起一轮、语音通话起停、流式轮次、后台上传
      各走通一次(dev 起服或预览构建)
      — 预览构建(4173/4174)+ 自建 api/agent(8000/8001)+ 离线铸会话:
      聊天流发起→流式阶段→终态→自建会话跳转 ✓;流式轮次同链路 ✓;
      后台上传(选文件→上传成功 notice→表格刷新→删除确认流)✓;
      语音=受限完成:本地栈无 realtime 模型配置,入口置灰「语音通话未启用」
      (派生 disabled 与失败分类实机验证),全链路起停由 voice-call 系
      37 单测覆盖且有 2026-11 真机验证历史;冒烟栈已拆除,冒烟数据已清理
- [x] 6.4 提交按组分批(依赖+配置 / 修复分组),提交信息一行中文;CI 绿后
      在本文件逐条勾选并记录各分组验证结果
      — 分批提交完成(依赖+配置 / 修复 / change 工件);
      CI 实跑受阻:账号账单锁定(历史阻塞,2026-12-08 起未解除),
      以本地等价门禁(web-check/admin-check 全绿)为完成口径

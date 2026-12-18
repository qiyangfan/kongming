# Design

## Context

参见 `proposal.md` 的 Why。`packages/ui/src/data-view.tsx` 已被孔明多处页面使用，但聚合同步脚本从 `apps/web/src/components` 读取共享标准件并将 `data-list.tsx` 同步到锦官。孔明把基础 UI 和 `cn` 工具分别放在 `packages/ui/src`、`packages/api-client/src/utils.ts`，锦官把对应组件和工具放在 `web/src`；两边已有 API 可用，但孔明 web 当前没有对应的本地路径映射。

## Goals / Non-Goals

**Goals:**

- 在同步源目录提供 Article 6 所需的表格/卡片双视图列表组件。
- 让列声明统一控制单元格渲染、桌面数值样式、移动卡片字段和行操作。
- 组件依赖仅使用两仓均有的 UI 标准件与 `cn` 工具；孔明的 TypeScript、Vite 与 Vitest 使用精确 alias 将共同导入路径映射到 `packages/ui/src` 和 `packages/api-client/src/utils.ts`。

**Non-Goals:**

- 替换或包装 `packages/ui` 中的 `DataView`。
- 把查询、分页、筛选、错误处理、业务确认或业务动作放进列表组件。
- 增加第三方表格依赖或更改聚合同步脚本。

## Decisions

### 1. 新建应用共享件，保留现有 DataView

在 `apps/web/src/components/data-list.tsx` 定义独立的 `DataList` API。组件使用两仓一致的 `@/components/ui/*`、`@/components/empty-state` 与 `@/lib/utils` 导入；孔明应用配置将这些精确路径映射到 `packages/ui/src` 和 `packages/api-client/src/utils.ts`，锦官沿用本地 `web/src`。这样同步脚本可逐字节复制组件，且不影响现有 `@kongming/ui/data-view` 导入者。把 `DataView` 迁移或重命名会扩大影响面，并迫使本变更触及与锦官无关的页面。

**替代方案：** 修改 `packages/ui/src/data-view.tsx` 并扩展同步脚本。该目录由工作区包导出，当前同步脚本不会复制其中组件；增加跨目录同步规则会扩大基础设施范围。

### 2. 声明列、行键和行操作

列声明包含稳定键、固定表头、可选移动行级标签、可选渲染器、移动卡片优先级和 `numeric` 标记。只有声明移动优先级的列进入卡片；优先级最高的列作为卡片标题，其余列按优先级排列。移动标签可按行生成，以适配同一数据字段在不同状态下的含义；桌面表头保持固定。行键由调用方提供。行操作声明在桌面行内呈现，在移动端收进溢出菜单；显隐、禁用、动态文案由同一行操作声明计算。

数值标记统一提供桌面右对齐与等宽数字样式；移动卡片采用标签在上、值在下和左对齐布局，保留等宽数字。调用方的单元格渲染器在两种形态复用，避免格式分叉。

**替代方案：** 只抽列数组而由页面继续分别渲染表格和卡片，无法保证两种形态使用相同的字段、格式与操作。

### 3. 页面继续拥有业务状态

组件提供加载态、空态和列表呈现；错误提示、分页、筛选与确认流程继续由页面管理。组件的行操作只触发调用方传入的处理函数，不自行确认破坏性操作。

**替代方案：** 把所有列表周边状态抽入 `DataList` 会把页面业务状态与通用呈现耦合，并增加不必要的配置分支。

## Risks / Trade-offs

- [孔明与锦官 UI 基础件出现 API 差异] → 只依赖现有 `Table`、`Button`、`DropdownMenu`、`EmptyState` 的共同 props 和 `cn` 函数；同步前后逐文件比较并分别运行检查。
- [页面遗漏移动优先级或数值标记] → 组件测试验证移动字段选择和数值样式；页面迁移测试由锦官变更承担。
- [新增组件与现有 DataView 能力重叠] → 明确用途是满足 Article 6 跨仓共享源和数值列契约，现有消费者保持原样，不复制到 `packages/ui`。

## Migration Plan

1. 先加入组件测试，再实现 `DataList`。
2. 运行组件测试、`pnpm typecheck`、`pnpm lint` 与 OpenSpec strict 校验。
3. 通过后由聚合同步脚本同步到锦官；回滚时移除新组件与其新增规格，不影响现有 `DataView` 页面。

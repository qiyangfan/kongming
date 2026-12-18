# Proposal

## Why

隆中前端宪法 Article 6 要求桌面表格与移动卡片由单一列表定义驱动，并要求数值列使用统一呈现；现有 `DataView` 位于 `packages/ui`，聚合同步脚本不管理该路径，锦官也无法按现有共享标准同步使用。新增一个位于聚合同步源目录的 `DataList`，为锦官目标页面提供一致的列表呈现与声明 API。

## What Changes

- 在 `apps/web/src/components/data-list.tsx` 新增共享 `DataList`，由同一份列、行键和行操作声明驱动桌面表格与移动卡片。
- 增加 `numeric` 列声明：桌面数值右对齐并使用等宽数字，移动卡片按标签在上、左对齐显示等宽数值。
- 支持按行生成移动卡片字段标签，同时保留桌面表格的固定表头。
- 复用现有 UI 基础组件；空态、加载态、行操作与破坏性操作确认边界保持明确。
- 为孔明 web 的 TypeScript、Vite 与 Vitest 配置增加精确路径别名，使共享文件使用的 `@/components/*` 与 `@/lib/utils` 在孔明和锦官分别解析到本仓标准件与工具。
- 为 `DataList` 增加组件测试，覆盖双视图字段、格式化、行级卡片标签、数值列、行操作、空态与加载态。
- 保留 `packages/ui` 中现有 `DataView` API 与使用页面，不在本变更中迁移其他列表。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `mobile-experience`：补充桌面与移动列表字段、格式化结果及行操作一致，以及数值列的响应式呈现要求。

## Impact

- 新增 `apps/web/src/components/data-list.tsx` 及对应共享组件测试；修改孔明 web 的 TypeScript、Vite 与 Vitest alias 配置。
- 新增 `mobile-experience` 规格增量；不改变 API、数据契约或依赖。
- 聚合同步脚本已包含 `data-list` 源文件，无需修改脚本；后续由脚本同步到锦官。

## Non-goals

- 不迁移孔明现有 `DataView` 页面或改变其 API。
- 不修改 `packages/ui/src/data-view.tsx`、同步脚本或其他仓库的列表实现。
- 不引入表格库、运行时依赖、排序、列显隐或虚拟化。
- 不把查询、分页、筛选、业务动作或破坏性操作确认移入列表组件。

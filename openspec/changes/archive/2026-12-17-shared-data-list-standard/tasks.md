# Tasks

## 1. DataList 共享标准件

- [x] 1.1 在 `apps/web/src/test/shared/data-list.test.tsx` 覆盖桌面/移动字段与格式共用、行级移动标签、数值列样式、行操作、加载态和空态；运行该定向测试并确认新组件尚不存在时失败。
- [x] 1.2 为孔明 web 配置 TypeScript、Vite 与 Vitest 的精确组件 alias；在 `apps/web/src/components/data-list.tsx` 实现双视图共享组件并保留页面对错误、分页、筛选与破坏性确认的所有权；运行组件测试确认全部行为通过。
- [x] 1.3 运行 `cd apps/web && pnpm typecheck && pnpm lint` 与 `openspec validate 2026-12-17-shared-data-list-standard --strict`，确认共享组件和规格均通过。

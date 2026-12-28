# Proposal

## Why

全仓只读评审暴露出跨租户/团队/数据源隔离缺口、认证会话面混用、外部写操作重复执行、
审计失败重试与负载分析边界、Agent 恢复重放、前端共享规则漂移等问题。前几轮只覆盖
工作区改动，本次以完整仓库为范围逐模块核对并收口已证实缺陷，同时补齐回归测试和
行为契约。

## What Changes

- **认证与权限**：用户端与管理台 access token 以 `surf` 隔离，管理台接口增加
  `AdminUser` 依赖；租户列表过滤 `ACTIVE`；OIDC state 改为每个待完成登录独立
  Cookie，保留旧聚合 Cookie 读取兼容并解决并发回调互相覆盖；Redis state 非对象
  或字段类型异常按无效 state 返回 401。
- **租户、团队与数据源隔离**：聊天历史 RAG 样本与召回按当前租户团队过滤；新增
  迁移 `0092_query_hist_visibility`，`query_history.visibility_verified` 默认
  `FALSE` 后改默认 `TRUE`，存量未验证样本退出召回；文档删除/补全/分块接口按
  `datasource_key` 校验归属；列注释按团队可见性过滤；评分证据按租户+数据源查询；
  实体查询异常不再记为成功；数据源测试连接只在连接目标完全一致时复用库存密码；
  连接器存量密钥仅限已保存允许主机；MCP/连接器补齐 SSRF 限制。
- **可靠性与状态机**：工具确认执行前写入 `EXECUTING`（迁移
  `0091_tool_confirm_execution_state`），中断后恢复提示先核实外部结果，不自动
  重放；系统公告保留原幂等行为。Agent 检查点写入改为单次 PUT；恢复异常向上报告，
  不再回退整步重放；确认后继续同批剩余调用；流式问答只输出唯一终态帧；内部令牌
  常量时间比较；附件路径编码。控制面快照先应用身份缓存再发布；用量失败事件回队；
  团队删除/改角色锁团队防末位 OWNER 竞态。
- **审计、文档与 Agent 细节**：审计与护栏共享失败重试队列，失败项留在队首直到
  成功或取消；负载分析下沉用例层并先取元数据再读 SQL（1000 条 / 16 MiB / 409
  并发删除检测）；RAG 回调校验响应形状，实体抽取作业状态与私网地址检查补齐，
  导入过期回收按最新更新时间判定，落盘后登记失败清理孤儿文件，embedding 数量
  校验；前端统一使用共享下载/错误响应函数。
- **前端与共享标准**：错误页接收应用提供的返回入口（管理台按权限选管理入口）；
  日期显示统一走 `datetime.ts`，新增 `formatSessionDateTime` 与 `startInclusive`；
  权限过滤管理台导航和敏感操作入口；修复登录后用户信息刷新、确认框待定文案、
  公开问答表单、QueryClient 默认重试与登出清缓存等行为；共享组件标准名与同步
  源对齐 `DataView` / `packages/ui/src`。
- **契约与规格**：更新 `contracts/openapi.json` 与生成类型；同步主规格
  `rag`（未验证存量样本不参与召回）和 `tool-calling`（执行前落状态、恢复不重放）。

## Capabilities

主规格 `rag` 与 `tool-calling` 已直接更新；本归档仅记录本次评审修复与验证，
不再生成增量 spec（`skip_specs: true`）。

## Impact

- 迁移：`0091_tool_confirm_execution_state`（降级把 `EXECUTING` 收敛为 `ERROR`
  后恢复原 CHECK）、`0092_query_hist_visibility`（降级删除标记列，之前隐藏的
  未核验旧样本会重新进入召回）。
- 部署影响：升级后旧的缺少 `surf` 的 access token 需重新登录以获取新令牌；管理台
  旧会话同样重新登录。文档删除/补全/分块接口新增可选 `datasource_key`，缺省为
  `default`，非默认数据源调用方需显式传入。
- 数据影响：0092 升级后历史 `query_history` 旧行默认未验证并退出召回，由修复后的
  回写重新验证后恢复，不会自动把旧公共样本改回团队范围。
- 共享标准：聚合目录 `FRONTEND-CONSTITUTION.md` 与同步脚本已按本仓
  `packages/ui/src` / `DataView` 调整。

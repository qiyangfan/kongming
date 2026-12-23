# Tasks

## 1. 上游连弩绑定补丁

- [x] 1.1 连弩仓:PyO3 补 `guard_with_catalog` / `release_with_catalog`(镜像 interpret 的 catalog 归一与 detach 模式)+ 门面薄包装与类型标注 + 绑定回归测试;CHANGELOG 登记;本地干净 worktree 全量 python 套件绿
- [x] 1.2 连弩仓本地构建安装到孔明双面 venv,真引擎契约冒烟(列规则 + 目录的 guard/release 路径)通过;发布与升 pin 待 owner 授权(另批执行)

## 2. 列级策略存储(测试先行)

- [x] 2.1 失败测试:标签/规则两表的领域模型与仓储契约(四元组唯一、租户归属、规则引擎构造校验 fail-closed、停用规则不进生效集)
- [x] 2.2 Alembic 迁移:`sys_datasource_column_tag` / `sys_datasource_column_rule`(ADR-004:UUID v7 主键、状态列 VARCHAR+CHECK、timestamptz);域包按 router→service→models→repository 分层,领域零框架依赖
- [x] 2.3 管理端点(标签/规则 CRUD + 启停)与契约导出:`make contracts` 零漂移提交;越权与非法规则路径测试绿

## 3. 目录文档构建

- [x] 3.1 失败测试:目录合成(内省结构 + 标签并入 + 三级完整性标记如实)、缓存定向失效(标签/规则/数据源变更)、内省异常对象标不完整不阻断
- [x] 3.2 目录构建服务实现(复用 semantic 内省查询模式;schema 集与执行路径同源);测试绿

## 4. 执行管线接入(测试先行)

- [x] 4.1 失败测试:列规则数据源行+列一并注入(引擎产物 + ds_N 参数)、系统调用走列级放行、拒绝/限额/目录缺失三码 fail-closed 落审计、未配置数据源逐字节不变、产物过复检三件套
- [x] 4.2 `_apply_defenses` 列级分支实现(策略文档合成:列规则段 + 防火墙段;引擎异常请求级降级留痕);相关套件绿
- [x] 4.3 真引擎契约测试:冻结语料形态 + 脱敏产物再判定 PASS + 限定名引号形态与 search_path 交互用例

## 5. 管理台列级策略 UI

- [x] 5.1 数据源详情列标签/列规则管理(增删改查、启停、破坏性操作 AlertDialog 确认、校验失败展示引擎原因);类型生成自契约,禁手写
- [x] 5.2 `pnpm typecheck && pnpm lint` + 宪法自检 grep 全绿;375/768/1280 三档 + 亮暗两态走查完成(2026-12-23 真实 Keycloak SSO 会话:本地 fujie 栈 + demo 账号;期间修 index.css 缺失依赖 tw-animate-css,列规则校验失败文案补引擎原因上屏);走查截图存 fujie-walkthrough/

## 6. eval 层承接

- [x] 6.1 列级策略评测题集(独立 datasource_key 夹具:标签/规则注入与清理;脱敏形态/拒绝/不返回断言);数据集完整性兜底测试绿
- [x] 6.2 评测运行纳入门禁口径 + 隔离用例绿(test_eval_datasets 26 passed 含夹具隔离与完整性);真实链路评测 2026-12-23 跑通(独立数据源 column_policy_eval + eval-owner 形 token,经 muniu 网关 deepseek-chat:脱敏断言/拒绝 BLOCKED+码/omit 规格两分支;运行配方入 HANDOFF);期间修复 blocked_friendly 缺列级码映射与 REJECTED error_detail 缺原始原因(通用修复,chat 回归 23 绿)

## 7. 收口

- [x] 7.1 spec deltas(sql-execution/column-policy)`openspec validate --strict` 绿;全量 `--all --strict` 不回落;HANDOFF 现值更新
- [x] 7.2 api 面全量门禁绿(make check 子集 + contracts 漂移门禁);评审循环(ai-code-review)完成
- [x] 7.3 后续项登记:连弩发布授权后升 pin 移除缺陷兼容分支;标签覆盖率运营与自动推断评估待真实使用反馈

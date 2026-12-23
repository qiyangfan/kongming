# Tasks

## 1. 上游连弩绑定补丁

- [x] 1.1 连弩仓:PyO3 补 advisory 方法(镜像 interpret 模式,入参 sql/policy/catalog,默认 options)+ 门面薄包装与类型标注 + 绑定回归测试;CHANGELOG 登记;本地干净 worktree 全量 python 套件绿
- [x] 1.2 与列级域绑定补丁(2026-12-22-column-rules-masking 1.1)同批发布;孔明本地构建安装,真引擎契约冒烟通过;升 pin 待 owner 授权

## 2. 审计理解端点(测试先行)

- [x] 2.1 失败测试:解释端点(interpretation/1 透传、防火墙策略重放结论与行 verdict 码对应、无目录时依赖目录检查缺席可辨、不落库不执行 SQL)、审核端点(advisory/1 透传、三档与编号完整、依赖目录规则无目录跳过)、引擎不可用时稳定错误(与「无发现」可分)、越权行与审计查询同形不可见
- [x] 2.2 audit 域扩展实现(两个只读子资源端点;目录可用性探测接列级策略域构建服务);套件绿
- [x] 2.3 契约导出:`make contracts` 零漂移提交

## 3. 管理台解释与审核面板

- [x] 3.1 审计详情「SQL 解释」面板(结论/语义/画像/血缘分区,编号一一对应,中文文案单点维护)+「审核发现」面板(按级别分组、规则编号+位置+建议);按需加载,失败可重试(ErrorAlert/EmptyState 标准件)
- [x] 3.2 `pnpm typecheck && pnpm lint` + 宪法自检 grep 全绿;375/768/1280 三档 + 亮暗两态走查完成(2026-12-23 真实 Keycloak SSO 会话:fujie 本地栈 + demo 账号;解释四块与审核发现分组渲染经真实审计行验证;前置条件=双面 venv 重装含新绑定的本地 wheel);截图存 fujie-walkthrough/

## 4. 真引擎契约测试

- [x] 4.1 interpret/advisory 真引擎契约冒烟(阻塞语句解释、通过语句解释、审核发现形状、目录携带与缺席两形态),钉住 contract_version

## 5. 收口

- [x] 5.1 spec delta(sql-understanding)`openspec validate --strict` 绿;全量 `--all --strict` 不回落;HANDOFF 现值更新
- [x] 5.2 api 面全量门禁绿;评审循环(ai-code-review)完成
- [x] 5.3 后续项登记:advisory 误报分布观察结论与生成侧/eval 接入再评估;profile/lineage 独立绑定待消费场景

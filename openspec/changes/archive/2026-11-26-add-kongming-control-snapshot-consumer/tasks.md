# Tasks

## 1. 快照客户端

- [x] 1.1 拉取/ETag/版本/缓存。验证：304、版本收敛。
- [x] 1.2 启动 last-known 与后台刷新。验证：锦官缺席启动。
- [x] 1.3 服务身份 + 签名校验。验证：匿名 401/403；签名失败拒绝。
- [x] 1.4 边界负向：服务域配置/权限码不在快照。验证：字段检查。

## 2. 安全与契约

- [x] 2.1 安全类 fail-closed。验证：缺失/非法拒绝。
- [x] 2.2 契约测试。验证：快照 envelope 一致。
  - 2026-12-13 补:锦官 X-01 v1 冻结契约 vendor 至 `tests/control_contracts/`,
    `test_control_contracts.py` 用锦官金样例(snapshot-kongming.json)双向对拍——
    样例合 snapshot schema,孔明 parse_snapshot 验签解析出一致记录;
    schema 版本 pin v1,随 make api-check 全量跑。

## 3. 验收与独立运行

- [x] 3.1 权限负向与跨租户用例。验证：未授权 401/403,跨租户 404/不可见。
- [x] 3.2 审计断言。验证：每次写操作有审计记录；普通列表只读不写审计；敏感详情/导出按审计策略。
- [x] 3.3 独立运行/降级 smoke。验证：停掉管理面或其他仓,本服务核心流程不受影响；管理面停服仅局部不可用。
- [x] 3.4 契约与生成客户端。验证：OpenAPI/生成物无漂移；跨仓契约测试必跑（X-01）。
- [x] 3.5 Greenfield 重置：删除/禁用旧控制数据与旧 spec 需求。验证：无兼容/双轨分支,旧端点/旧表不存在或只读历史。


> 2026-11-27 实施备注:跨仓契约(X-01)与 fujie client/真实 Keycloak 联调未就绪,
> 对应任务保持未勾选并登记为阻塞;本仓机制与本地验证已完成。

本地证据:
- `apps/api/kongming/control/{snapshot,payload,client,identity,store}.py`;
  `tests/test_control.py` 覆盖验签失败、缺安全节、304、版本回退、
  last-known、stale 与 managed 安全闸 503。
- 快照载荷只含六节,含未知节整体拒绝;服务域配置/权限码不在 schema 内。
- 本地 `sys_tenant`/`sys_user`/成员表作为 last-known 执行缓存,由快照收敛;
  旧租户/成员写端点返回 403。
- 2.2 / 3.4 的跨仓对拍依赖 `2026-11-26-add-control-contract-harness`(X-01)
  冻结 wire 契约;当前以本仓 v1 envelope 自测,标**阻塞**。

# Tasks: add-chat-turn-resume

## 1. 迁移与轮状态(测试先行)

- [x] 1.1 先写失败测试:chat_turns 仓储(插在途行、CAS 更新终态、按会话查
      最近轮、扫描认领 SQL 形态)、状态与 trace 唯一约束
- [x] 1.2 新迁移 `0077_chat_turns`(DDL 按 design D1;ADR-004;0076 已被占用顺延)
- [x] 1.3 流式路径接线:prepare 与 USER 行同事务插 RUNNING;三类收敛点
      (persist 系列)更新终态+应答行 id;单测覆盖三态与「轮/消息终态不分叉」

## 2. 重放缓存

- [x] 2.1 重放缓存封装(XADD MAXLEN、EXPIRE、XRANGE/XREAD BLOCK、DEL),
      镜像失败仅告警不抛;单测(真 Redis,复用测试栈配方)
- [x] 2.2 stream_runner 镜像接线:过程帧(校验通过后)与 result/error 终态帧
      入队处同步镜像;短路与取消收敛帧也镜像;单测断言「直播不受 Redis 故障
      影响」
- [x] 2.3 重放缓存 TTL 配置 `KM_CHAT_REPLAY_TTL_SEC` 缺省 1800,登记
      `.env.example`

## 3. 重看端点(契约变更)

- [x] 3.1 `GET /chat/sessions/{sid}/stream`:归属校验(404 同形)、会话→
      当前轮解析(RUNNING 优先,终态宽限期内次之)、回放+阻塞续读生成器、
      15s 心跳、Last-Event-ID/`after` 偏移;集成测试覆盖:在途补看续播、
      终态整段回放、越权 404 同形、缓存过期 404
- [x] 3.2 `make contracts` 再生成 openapi.json 与 api-client(ADR-005);
      公开事件类型零新增(复用既有 SSE 协议模型)
- [x] 3.3 取消端点对已收尾轮应答落库结果的回归测试(FAILED 行命中
      `_settled_without_turn` 路径)

## 4. 崩溃收尾

- [x] 4.1 先写失败测试:启动扫描——悬空 RUNNING 轮被认领收尾(FAILED 行
      友好文案+终态+清缓存)、无悬空轮零动作、重复执行幂等
- [x] 4.2 实现扫描接线(FOR UPDATE SKIP LOCKED 行级认领;认领→落 FAILED
      行→回写应答 id→DEL 缓存);多实例并发双启动测试
- [x] 4.3 中途崩溃边界核对:认领后未落应答行的行不再被二次扫描(登记于
      design 边界,测试固化)

## 5. web 接线

- [x] 5.1 会话视图:末条 user 无应答时先试重看端点(复用 SSE 解码器渲染
      过程帧与打字机),404/失败回落既有有界回查(行为不变)
- [x] 5.2 界面走查:375/768/1280 三档 + 亮暗两态;断网重连/刷新/取消三场景
      过一遍(2026-11-30 实测:刷新/断网后重看接管,取消终态不续播,六态无
      页级横向溢出)

## 6. 门禁与收尾

- [x] 6.1 `make check` 各阶段与 `make admin-check` 全绿;契约漂移门禁因改动未提交以生成物幂等验证(提交后 `make check` 可绿)
- [x] 6.2 docs/HANDOFF.md 补:重放缓存键族与 TTL、chat_turns 无清理任务
      边界、078 重开依据一句话索引

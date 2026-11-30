# Design

## Context

现状:`stream_runner.AgentStreamConsumer` 后台消费 agent 流(断线续存已具备,
生产者不死则流照常跑完);帧出口是进程内 `asyncio.Queue` → SSE 生成器直转,
无任何镜像;USER 行在 `_record_user_turn` 落库,assistant 行只在
`finalize/persist_unavailable/persist_cancelled` 三处收敛点落库;在途登记
(`InflightTurns`/agent 侧 `InflightRegistry`/跨实例 federation)全部为进程
内存或取消指针,无恢复语义。任务通道已有「检查点+启动标中断+显式恢复」全套
(graph/checkpoints.py、task/router.py /resume),聊天通道刻意未接。
078 回查=前端有界轮询历史端点,数据只有终态后才有。

## Goals / Non-Goals

**Goals:**

- 刷新/断线后,用户能重新看到该轮过程帧并续看至终态(跨实例可用)。
- 进程崩溃后,悬空轮有确定性收尾(FAILED 行+终态),不留永久无应答问句。
- 原直播链路时延与可用性零劣化(镜像失败只降级)。

**Non-Goals:**

- 聊天通道图存档续跑(崩溃=FAILED+重问;业界聊天产品同形态)。
- 语音媒体流重放、多设备推送、chat_turns 清理任务。

## Decisions

### D1 轮状态:新表 `chat_turns`,不用 USER 行状态位、不只靠 Redis

USER 行状态位会与「消息三态」语义冲突(USER 行当前恒 SUCCESS,展示层依赖
该口径);Redis 独扛则崩溃后无持久收尾依据。新表(ADR-004 一次建全):

- `id UUID PK`、`trace_id VARCHAR UNIQUE`、`session_id UUID`、`user_id UUID`
- `status VARCHAR + CHECK IN ('RUNNING','COMPLETED','CANCELLED','FAILED')`
- `assistant_message_id UUID NULL`、`created_at/updated_at timestamptz`
- 索引:`(status) WHERE status='RUNNING'`(扫描)、`(session_id, created_at)`

写入时机:prepare 与 USER 行同事务插 RUNNING(流式路径;同步路径不写——
单请求自完成);三类收敛点(persist 系列)更新终态+assistant_message_id。
行量级与消息同阶,不设清理任务(登记边界)。

### D2 重放缓存:Redis Stream(每 trace 一键),不用 List 轮询

选 Stream:XRANGE 按偏移回放 + XREAD BLOCK 阻塞续读,天然覆盖「补看+续播」;
entry id 直接作 SSE `id:` 字段,Last-Event-ID 协议语义成立。键
`chat:replay:{trace_id}`,XADD `MAXLEN ~1000` 近似封顶,终态后
`EXPIRE`(宽限 `KM_CHAT_REPLAY_TTL_SEC`,缺省 1800s)。镜像点:
`stream_runner._forward_process` 校验通过后与终态帧入队处,同步 XADD、
失败仅 `log.warning`(直播主路径零依赖 Redis)。

备选否决:内存 ring(不跨实例、随进程崩——正是缺口本体);List+轮询
(无阻塞读、偏移语义要自造)。

### D3 重看端点:会话粒度解析当前轮,SSE 直出

`GET /chat/sessions/{sid}/stream`:归属校验 → 查该会话最近 `chat_turns` 行:
- RUNNING 且重放缓存存在 → SSE:先 XRANGE(按 `after` 偏移,参数或
  Last-Event-ID,缺省 0)回放,再 XREAD BLOCK 循环续读,遇 result/error 帧
  下发后收束;心跳继承既有 15s 注释行机制;帧数据=镜像原帧,事件类型同形。
- 终态在宽限期内(缓存存在)→ XRANGE 全量回放至终态帧收束。
- 无轮行/缓存不可用 → 404 同形(与会话不存在不可区分,防枚举)。
认证与既有流式端点同防线(同构校验)。

origin 直播路径不动(队列直转,零新增时延);重看是独立消费端,二者并行
读同一缓存,互不干扰。

### D4 崩溃收尾:启动扫描+行级认领

接线点复用既有启动扫描模式(task 通道同款)。SQL 形态:
`UPDATE ... SET status='FAILED' WHERE id IN (SELECT id FROM chat_turns
WHERE status='RUNNING' ... FOR UPDATE SKIP LOCKED) RETURNING` —— 认领即
置终态,崩溃在收尾中途(FAILED 行未写)则该轮已非 RUNNING,下次扫描不再碰;
代价是极小概率「轮终态=FAILED 但应答行缺失」,登记为可接受边界(展示层按
「问句无应答」渲染,与今日形态一致,不再恶化)。认领成功的行:按
`persist_unavailable` 同形态落 FAILED 应答行 → 回写 assistant_message_id →
DEL 重放缓存键。

### D5 078 重开论证(从零重建,非引用旧裁决)

- 旧需求「结果不丢」:回查已满足,继续保留——本变更不动该结论。
- 新需求「过程可见」:历史端点的数据在终态落库前不存在,轮询在结构上
  无法提供;唯一出路是过程帧的进程外留底 + 读取端点。缓存与轮状态表本就是
  崩溃收尾的必要构件,重看端点是同一数据的第二消费者,边际成本低。
- 实测依据:react 多轮工具链与语音实测单轮 LLM 8–11s,整轮可达分钟级;
  盲等该时长与直播体验差距过大。
- 可证伪触发:日常轮时延 P95 收敛到秒级 → 重看端点退役,回查独立承载。

### D6 web 接线:先重看后回落

会话视图加载消息后,命中「末条 user 无应答」→ 先请求重看端点:成功则按
既有 SSE 解码器渲染(过程帧+打字机全复用);404/网络失败 → 走既有 078
有界回查,行为与今日逐字一致。不新增轮询/订阅基础设施。

## Risks / Trade-offs

- [Redis 不可用] → 镜像与重看整体降级:直播不受影响,重看 404,前端回落
  回查;崩溃收尾不依赖 Redis(仅清键失败留过期键,TTL 兜底)。
- [重放缓存被滥用(大帧)] → MAXLEN 封顶 + 帧本有形状校验与体积天然上界;
  TTL 硬上限。
- [扫描与进行中轮竞态] → 扫描仅认领启动时刻已存在的 RUNNING 行;新轮插入
  在事务内,启动窗口与请求窗口由行锁+状态条件隔离。
- [chat_turns 无限增长] → 行小、量级=消息;登记边界,未来随会话保留策略
  一并治理。

## Migration Plan

新迁移建表(nullable/索引如 D1);端点与镜像随代码上线,降级路径内建
(Redis 缺失→回落回查)。回滚:前端不调重看端点即回到 078 形态;表闲置
无害;已收尾的 FAILED 行保留(如实历史)。

## Open Questions

- 重看端点是否需要限流(与会话读端点同档即可,实施期对齐现有 rate limit
  配置,不影响契约)。

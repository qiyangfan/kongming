# 控制面跨仓契约固件(v1 冻结)

来源:锦官仓 `src/main/resources/contracts/control-plane/`(X-01 harness 产出,
contractVersion=v1),按原样 vendor 到本目录,孔明侧作为消费/生产方对拍的固定基准。

文件与对拍方向:

- `service-registration.schema.json` / `service-heartbeat.schema.json` /
  `health-event.schema.json`:孔明是**生产方**(ControlApiClient 上报),测试用
  真实 client 构造 payload 后按 schema 校验。
- `snapshot.schema.json` + `examples/snapshot-kongming.json`:孔明是**消费方**
  (parse_snapshot 验签解析),测试用锦官金样例走完整解析路径,并反验金样例
  合 schema。

同步纪律:锦官侧契约升版(如 v2)时,此处**有意**更新固件并同步调整
`test_control_contracts.py` 的版本 pin 断言;禁止静默覆盖。锦官侧未经升版
改动 schema 时,以锦官仓文件为准重对拍——两边 schema 文本不一致即属漂移,
先对齐再合码(锦官 spec control-contract-harness:失败阻断合并)。

## MODIFIED Requirements

### Requirement: 文档管理与隔离

管理端点(列表/上传/删除/详情)SHALL 要求权限点 system:document:manage(仅 SUPER_ADMIN 种子覆盖),按 tenant+datasource 双过滤;非超管 403;伪造 datasource_key 同形拒绝。文档列表端点 SHALL 有界:接受可选 `limit`/`offset`,缺省即单页上限(文档列表 1000、块列表 2000),越界取值 SHALL 返回 422,超上限 SHALL 截断并告警,SHALL NOT 静默返回不完整结果。文档名 SHALL NOT 含「 §」(来源标识按该分隔符反解文档名),上传与异步导入 SHALL 拒收。

#### Scenario: 非超管拒绝

- GIVEN 角色不含 system:document:manage
- WHEN 访问文档管理端点
- THEN 返回 403

#### Scenario: 列表分页有界

- **GIVEN** 某数据源文档数超过单页上限
- **WHEN** 管理端按缺省参数列文档或块
- **THEN** 返回单页上限条数并记录截断告警
- **AND** `limit`/`offset` 越界时返回 422

#### Scenario: 文档名含来源分隔符被拒收

- **GIVEN** 上传或异步导入的文档名含「 §」
- **WHEN** 提交该文档
- **THEN** 拒绝入库并返回可识别错误,SHALL NOT 落库后反解出错误文档名

### Requirement: 文档实体角色索引与异步抽取

文档入库 SHALL 为子块建立带角色的实体索引:抽取输出 SHALL 带角色(运营商/
注册号/型号/产品/合同号/地点/人名/组织/事件/其他),未知角色 SHALL 落为
其他;实体匹配键 SHALL 做确定性规范化并收敛企业法律形式后缀(仅词尾且前接
空白或逗号),原文名 SHALL 原样保留。上传与异步导入 SHALL 只登记抽取作业并
与文档写入同事务提交,SHALL NOT 等待抽取;后台作业 SHALL 领取、重试至上限
并落终态,进程重启 SHALL 回收未完成作业;抽取失败 SHALL NOT 阻断文档可用。
管理端 SHALL 提供既有文档补抽入口:补抽成功 SHALL 清除该文档未执行的排队作业;
补抽抽取或落库失败 SHALL 返回 502 `DOC_ENTITY_FAILED` 并保留排队作业,SHALL NOT
报成功并清作业(与「文档确实没有实体」同形,且该文档再无抽取机会)。

#### Scenario: 角色与法律后缀收敛

- **GIVEN** 同一运营商在两份文档中分别写作「ACME AIR INC」与「ACME AIR LLC」
- **WHEN** 实体索引建立并被用作匹配键
- **THEN** 两条记录匹配键一致(可桥接),原文名各自保留

#### Scenario: 上传不等待抽取

- **GIVEN** 部署已配置抽取端点
- **WHEN** 上传或异步导入一份文档
- **THEN** 文档写入与作业登记同事务提交后即返回,抽取由后台执行

#### Scenario: 失败重试与终态

- **GIVEN** 某文档抽取出站失败
- **WHEN** 后台作业处理该文档
- **THEN** 作业回队重试至上限后落失败终态并留存原因,文档本身照常可检索

#### Scenario: 重启回收未完成作业

- **GIVEN** 进程在作业执行中退出
- **WHEN** 新进程启动
- **THEN** 滞留的执行中作业回到排队态并被重新领取

#### Scenario: 既有文档补抽

- **GIVEN** 部署已配置抽取端点且某文档无实体
- **WHEN** 管理员调用补抽入口
- **THEN** 该文档实体覆盖式重建,未执行的排队作业被清除,不重复出站

#### Scenario: 补抽失败保留排队作业

- **GIVEN** 管理员调用补抽入口,抽取或落库失败
- **WHEN** 入口返回
- **THEN** 返回 502 `DOC_ENTITY_FAILED`,该文档的排队作业保留(仍可由后台重试)
- **AND** SHALL NOT 返回成功且实体数为 0

# Tasks: add-multimodal-document-ingestion

## 1. 基线与支持矩阵

- [ ] 1.1 锁定支持矩阵:数字文本、扫描/混合 PDF、数字表格/多栏、
  明确排除的手写/低清/印章/跨页表格;矩阵写入 evals README
- [ ] 1.2 建公开可引用 PDF 语料(含表格/多栏)与渲染扫描/噪声/旋转样本;
  记录来源、许可、生成参数、是否人工评审
- [ ] 1.3 先跑现有 103 个文档题面与 5 格式回归作为零回归基线;记录
  数字文档来源命中、检索指标、页均成本/延迟
- [ ] 1.4 预登记质量/成本门槛(D9),实施期间不改判据;不达标停止在
  `auto` 评估,不进入默认启用

## 2. 数据模型与作业状态(测试先行)

- [ ] 2.1 先写失败测试:QUEUED→RUNNING→SUCCEEDED/FAILED/CANCELLED、
  进程重启 RUNNING 收敛、取消、租户/数据源隔离、同一文档并发导入冲突
- [ ] 2.2 Alembic 0077:新增 `rag.document_import_jobs`、
  `rag.document_pages`;`rag.documents` 增 page_count/parse_profile/
  parser_version;`rag.document_chunks` 增 page_start/page_end/block_seq
- [ ] 2.3 作业仓储:`FOR UPDATE SKIP LOCKED` 领取、状态迁移、进度更新、
  终态清理;tenant/datasource 二次校验;失败保留可诊断错误
- [ ] 2.4 源文件落盘与保留期:路径零拼接、租户隔离、终态清理、启动恢复;
  不把原文/页图写入日志
- [ ] 2.5 作业原子性测试:任一页失败/取消/异常时旧文档与旧块不变;
  全部页成功并通过结构校验后才 replace

## 3. 页级路由与结构化抽取(测试先行)

- [ ] 3.1 页级路由纯函数:文本层长度/质量、空白页、页图需求、auto/
  visual 档;数字文本页零视觉调用;路由结果可观测
- [ ] 3.2 agent 内部 vision 页端点:单页图片+页号,内部令牌,图片大小/
  页数/超时上限;复用模型注册表 `task=vision`,不接数据库
- [ ] 3.3 结构化输出 schema:页/块类型/阅读顺序/表格行列/caption/置信度;
  拒绝 page_no 不符、跨页块、超限、空块和编造结构
- [ ] 3.4 抽取式提示与拒绝规则:只转写不总结;图片描述不进可引用正文;
  模型不可用/未配置/白名单外显式失败
- [ ] 3.5 fake vision provider 单测:成功、非法 JSON、超时、空页、
  表格畸形、跨页块、模型拒绝;所有失败路径不得落半成品
- [ ] 3.6 provider/模型版本记录:作业行保存 provider/model/parser_version,
  便于失败归因与重跑;不改问答图

## 4. 分块、索引与引用

- [ ] 4.1 布局感知分块:页/块→父块/子块;标题、段落、表格、图片边界;
  表格独立块,不拍平成一行
- [ ] 4.2 页码/块序号写入块;`source_ref` 含页/块;存量文档字段 null,
  检索行为不变
- [ ] 4.3 原子 replace 与 content_hash 幂等:同名覆盖、相同内容+同解析档
  +同版本跳过;不同档/版本显式重跑
- [ ] 4.4 分块/检索单测:父子关系、表格块、页码来源、稳定引用键、
  RRF/父块 top-5 零回归
- [ ] 4.5 文档删除/数据源删除级联清理作业、页、块、实体;跨租户不可见

## 5. API 与契约

- [ ] 5.1 新增 `POST /system/document/imports`(202)、
  `GET /system/document/imports/{job_id}`、列表、cancel;权限
  `system:document:manage`,tenant/datasource 校验与旧端点同源
- [ ] 5.2 请求/响应 Pydantic 模型与错误码:页数超限、profile 非法、
  provider 未配置、作业不存在、并发冲突、取消终态
- [ ] 5.3 旧 `POST /system/document/upload`、`DocUploadOut`、旧文档接口
  逐字兼容;新增字段仅可忽略追加
- [ ] 5.4 `make contracts` 重新生成 OpenAPI/前端类型并提交产物;
  contracts-check 绿
- [ ] 5.5 安全测试:伪造 datasource/tenant、跨租户 job id、无权限、
  敏感文件名、超大文件、路径穿越/临时文件清理

## 6. 管理台

- [ ] 6.1 知识文档区接入导入作业:创建、排队/解析中/成功/失败、
  pages_done/pages_total、可行动错误;终态停止轮询
- [ ] 6.2 失败重试/取消与旧上传回退;文档列表显示页数/解析档;
  删除语义不变
- [ ] 6.3 共享标准件与响应式走查:375/768/1280、亮暗两态;窄屏对话框
  全屏;不新增页面骨架/裸表单控件
- [ ] 6.4 `pnpm admin-check` + 契约类型;轮询失败/超时/重复提交测试

## 7. 质量、成本与上线

- [ ] 7.1 支持矩阵语料跑 auto/visual 对照:数字页零视觉、扫描页来源
  命中、表格单元格准确率、失败关闭、页均成本/p95;结果写 evals README
- [ ] 7.2 预登记门槛全量执行;数字 103 题零回归;未达标保持关闭/
  缩矩阵,不以降质换成功
- [ ] 7.3 负向验收:provider 未配置、模型超时、低质量扫描、空页、
  跨页结构、非法 schema 均显式失败且不覆盖旧文档
- [ ] 7.4 部署配置:`KM_DOC_IMPORT_*` 开关、页数/并发/预算/保留期/
  provider 白名单;默认关闭,配置须证明到达进程
- [ ] 7.5 开启管理面/评估租户试用,记录作业与质量;通过后再讨论
  默认启用;旧上传保留兼容
- [ ] 7.6 更新 evals README、HANDOFF、ADR-016 与 roadmap 决策注记;
  无实现/无验收不写成已完成

## 8. 收口

- [ ] 8.1 相关 `make api-check`、`make agent-check`、`make admin-check`、
  `make contracts-check`、`make spec-check` 全绿
- [ ] 8.2 回滚演练:开关关闭→旧上传/旧检索逐字一致;作业/页表可保留;
  失败作业不阻塞后续导入
- [ ] 8.3 新路径达标后删除 Tesseract 主链路:移除 docparse OCR 回退、
  `KM_DOC_OCR_*` 配置、镜像 tesseract 包与 OCR 测试/文档;保留
  poppler/pdftoppm 供页图渲染。旧入口文本行为不变,扫描件改为显式
  指向新导入;不新增 Tesseract 开关,不保留长期离线降级档,离线需求
  另立变更。
- [ ] 8.4 归档前 `openspec validate --all --strict`,同步 spec delta/
  ADR/README;未实施任务不得标完成

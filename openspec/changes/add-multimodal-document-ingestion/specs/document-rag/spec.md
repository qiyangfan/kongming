# Spec Delta(document-rag)

## ADDED Requirements

### Requirement: 异步文档导入作业

系统 SHALL 提供异步文档导入：创建作业返回 202 与作业标识，状态至少包含
QUEUED、RUNNING、SUCCEEDED、FAILED、CANCELLED，并暴露页进度、错误码与
成功后的文档标识。作业 SHALL 按租户、数据源、文档名隔离，权限复用既有
文档管理权限点。全量页成功并通过结构校验后才 SHALL 原子替换文档与块；
单页失败、取消、进程重启 SHALL NOT 留下半成品或覆盖既有文档。旧同步
上传接口 SHALL 保持兼容。

#### Scenario: 导入作业成功

- GIVEN 管理员上传一份支持矩阵内的扫描 PDF
- WHEN 作业完成且所有页通过结构校验
- THEN 状态为 SUCCEEDED,页进度完整,新文档与块替换成功

#### Scenario: 单页失败不落半成品

- GIVEN 作业中某一页模型调用失败或结构非法
- WHEN worker 收敛作业
- THEN 作业为 FAILED,既有同名文档与块保持不变

#### Scenario: 进程重启恢复

- GIVEN 作业处于 RUNNING 时进程重启
- WHEN 服务启动扫描遗留作业
- THEN 作业收敛为 FAILED/中断,不谎称成功,可显式重试

#### Scenario: 租户边界

- GIVEN 其他租户的作业标识被提交
- WHEN 查询、取消或重试作业
- THEN 返回同形 404,不暴露作业存在性

### Requirement: 页级路由与结构化抽取

系统 SHALL 按页路由:文本层质量足够的页面使用文本解析;无文本层、文本
过短或显式高保真档的页面使用多模态结构化抽取。输出 SHALL 由页、块类型
(标题/段落/列表/表格/图片)、阅读顺序、表格行列、来源和可得置信度组成;
模型只 SHALL 抽取/转写,SHALL NOT 摘要、补写或把生成的图片描述写入可
引用正文。输出 MUST 通过结构校验;违规页 SHALL 使作业失败。系统 SHALL
NOT 把纯 OCR 文本作为视觉结果的成本前置层。

#### Scenario: 数字文本页零视觉

- GIVEN 一份文本层质量足够的数字 PDF
- WHEN 使用自动解析档导入
- THEN 该页不调用视觉模型,生成文本块

#### Scenario: 扫描页走结构化抽取

- GIVEN 某页无文本层且属于支持矩阵内的机器印刷扫描
- WHEN 自动解析档处理该页
- THEN 该页经多模态抽取生成页、块和来源

#### Scenario: 表格不拍平

- GIVEN 高保真档处理含表格的页面
- WHEN 结构化输出落库
- THEN 表格保留行列结构,不以一行文本替代

#### Scenario: 非法结构失败关闭

- GIVEN 模型返回页号不符、跨页块或畸形表格
- WHEN 作业校验该页
- THEN 作业为 FAILED,不写入文档或块

### Requirement: 页级来源与布局感知分块

结构化页/块 SHALL 生成父子块:父块按标题、章节、段落组或表格组组织,
子块在父块内滑窗。块 SHALL 保留页码与块序号,来源引用 SHALL 可定位到
页/块;表格 SHALL 独立成块,SHALL NOT 拍平成一行。稳定引用键仍由父块
主键派生;向量/全文召回、RRF、父块 top-k、精排与引用净化 SHALL 保持
既有行为。存量文档未重导入时新增来源字段为空,检索 SHALL 不变。

#### Scenario: 页级来源

- GIVEN 扫描文档的父块来自第 3 页
- WHEN 检索命中该父块
- THEN 来源可定位到第 3 页及块序号

#### Scenario: 表格独立块

- GIVEN 页面含一张价目表
- WHEN 生成父子块
- THEN 表格作为独立结构块保留行列文本和表格来源

#### Scenario: 检索零回归

- GIVEN 未重导入的存量文档
- WHEN 执行既有文档检索
- THEN 命中、排序、父块 top-k 和引用键与变更前逐字一致

### Requirement: 支持矩阵与质量门槛

系统 SHALL 维护可验收的文档支持矩阵:数字文本、扫描/混合 PDF、数字
表格/多栏;手写、低清、印章遮挡、跨页表格 SHALL 明确排除或另行承诺。
上线前 SHALL 以公开或授权语料建立基线并预登记来源命中、表格准确率、
失败关闭、页均成本与延迟门槛;数字文档既有题集 SHALL 零回归。未达标时
SHALL 保持默认关闭或缩小矩阵,SHALL NOT 以静默降质、空文本入库换取
成功。

#### Scenario: 数字文档零回归

- GIVEN 既有 103 个文档题面
- WHEN 新导入能力关闭或仅处理扫描页
- THEN 来源命中与检索指标不回归

#### Scenario: 扫描质量未达标

- GIVEN 扫描语料来源命中低于预登记门槛
- WHEN 决定是否默认启用
- THEN 保持关闭或缩矩阵,不把能力宣传为通用

#### Scenario: 不支持输入显式失败

- GIVEN 手写或低清页面不在支持矩阵
- WHEN 导入
- THEN 返回可行动失败,不以空文本或编造结构入库

### Requirement: 成本、配额与安全边界

系统 SHALL 只为需要视觉处理的页面调用模型;页数、并发、单作业预算、
租户日预算、超时和临时文件保留期 SHALL 为部署级上限。模型服务 SHALL
仅允许部署白名单内端点;页面图像与原文 SHALL NOT 写入日志正文或公开
存储;作业终态后 SHALL 按保留期清理源文件。模型调用 SHALL 由持有凭证
的控制面发起,文档存储凭证与数据库 SHALL NOT 进入零凭证的 agent 进程。

#### Scenario: 数字页不产生模型费用

- GIVEN 文档全部页面文本层可用
- WHEN 自动解析档导入
- THEN 视觉调用次数为零

#### Scenario: 超限与取消

- GIVEN 作业页数超过部署上限或被管理员取消
- WHEN worker 处理
- THEN 不继续调用模型,作业显式失败或取消,不覆盖既有文档

#### Scenario: provider 未配置

- GIVEN 视觉 provider 未配置或不在白名单
- WHEN 导入需要视觉处理的页面
- THEN 作业失败并返回可行动错误,不回退纯文本而不告知

### Requirement: 兼容与回滚

旧同步上传接口的请求/响应字段及文本、Markdown、DOCX 行为 SHALL 保持
不变;新导入 SHALL 以可选端点和部署开关引入。新导入开关关闭且 Tesseract
尚未删除时,行为 SHALL 与变更前逐字一致。Tesseract 删除后,旧入口的扫描
PDF SHALL 显式失败并指向新导入,SHALL NOT 静默回退或空文本入库。新导入
失败、取消或超限 SHALL NOT 覆盖同名的既有文档。存量文档 SHALL NOT 被
强制重导入或重算 embedding;新旧解析方式 SHALL 可在文档元数据中区分。

#### Scenario: 旧上传文本不变

- GIVEN 客户端仍调用旧同步上传接口上传文本类文档
- WHEN 上传成功
- THEN 响应字段与旧行为一致

#### Scenario: 删除 Tesseract 后扫描显式失败

- GIVEN 旧入口收到扫描 PDF,Tesseract 已从主链路删除
- WHEN 上传
- THEN 返回可行动错误并指向新导入,不写空文档、不静默回退

#### Scenario: 开关关闭

- GIVEN 新导入部署开关关闭
- WHEN 使用文档管理与检索
- THEN 行为与变更前逐字一致,不出现新能力痕迹

#### Scenario: 失败保留旧文档

- GIVEN 同名文档已存在,新导入失败
- WHEN 查询旧文档
- THEN 旧文档、块、检索与引用仍可用

#### Scenario: 存量文档不迁移

- GIVEN 升级前已存在的文档
- WHEN 升级后检索
- THEN 不重算 embedding,新增来源字段为空,结果不变

# ADR-016: 通用文档理解采用多模态结构化抽取,不建设通用 OCR

日期: 2026-11-29

状态: 已接受(2026-11-30;`add-multimodal-document-ingestion` 2.x-7.x 已实施
并完成 lab 验收,生产导入端点默认开启但不预置 vision 供应商;vision 未配置时
扫描页显式失败,文本页仍可用;Tesseract 已退出主链路与镜像)

## 背景

当前文档入库只有文本层解析与窄范围 Tesseract 回退:前者无法处理扫描件,
后者只产出文本行,不能恢复表格、多栏阅读顺序和页码来源;两条路径都不
构成生产级「通用文档理解」。产品主线是文档问答,真实输入包含扫描合同、
价目表、报表和混合版式 PDF,问题不是「有没有 OCR」,而是能否把文档变成
可信、可检索、可引用的结构。

外部生产系统的共同形态支持这一判断:

+ AWS Textract 异步作业以 S3 文档、`JobId`、SNS 完成通知和分页结果组织
  长文档处理,并返回表格/表单/布局与置信度;异步 PDF 上限 3,000 页/
  500MB,同步只覆盖短文档
  (<https://docs.aws.amazon.com/textract/latest/dg/API_StartDocumentAnalysis.html>,
  <https://docs.aws.amazon.com/textract/latest/dg/limits-document.html>)。
+ Azure Document Intelligence 的 `Analyze` 是异步 API,响应按页返回段落、
  表格、图片、章节、阅读顺序、span/bounding region 和置信度;布局模型
  支持 2,000 页/500MB
  (<https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/concept/analyze-document-response>,
  <https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/layout>)。
+ Google Document AI Layout Parser 直接输出 blocks 与 `chunked_document`
  分块、页码、表格/图片标注和祖先标题;其 RAG Engine 把布局感知分块作为
  文档摄取能力,并有页数、文件大小和解析请求配额
  (<https://docs.cloud.google.com/document-ai/docs/layout-parse-quickstart>,
  <https://docs.cloud.google.com/gemini-enterprise-agent-platform/build/rag-engine/layout-parser-integration>)。
+ Adobe PDF Extract 以自然阅读顺序输出结构化 JSON、表格单元格和图片,
  并可输出 Markdown (<https://developer.adobe.com/document-services/docs/overview/pdf-extract-api/>)。
+ Unstructured 的 PDF 策略在 `fast`、`hi_res`、`ocr_only` 间按文本可提取性
  和版式需求路由,只有无文本层时才 OCR;这支持「页级路由」而不是全量 OCR
  (<https://docs.unstructured.io/open-source/core-functionality/partitioning>)。
+ LlamaParse 以异步 Parse Job、页数组、Markdown/JSON、表格/布局/边界框
  和页面元数据交付文档解析结果
  (<https://developers.llamaindex.ai/llamaparse/parse/guides/response-format/>)。

结论:大厂做的不是「一个 OCR 接口」,而是**文本/布局/结构分层 + 异步作业 +
页级来源 + 配额与质量治理**。多模态模型可以承担图像页的识别与结构化,
但不能跳过这些产品层能力。

## 决策

1. **做通用文档理解,不做通用 OCR 引擎**。目标是把支持矩阵内的文档变成
   页/块/表格/图片/阅读顺序/来源组成的结构化文档;不承诺任意扫描件质量。
2. **文本层优先,图像/复杂页走多模态结构化抽取**。不再把 Tesseract
   作为主链路的成本层级;Tesseract 只作为迁移窗口,不提供长期开关或
   离线降级档,vision 路径通过质量门槛后随变更收口删除。避免
   「Tesseract 失败再 vision」的级联:前者的纯文本结果无法可靠判断版式
   错误,只会制造两条质量口径。
3. **异步作业是默认形态**。上传只创建导入作业,worker 逐页处理,状态为
   QUEUED/RUNNING/SUCCEEDED/FAILED/CANCELLED;全量页成功并通过校验后才
   原子替换文档与块;失败、取消、进程重启不得留下半成品索引。
4. **结构化输出与页级 provenance 是契约**。模型只做抽取/转写,不做摘要或
   自由补全;输出经过 schema 校验,表格保留行列,页码/块序号/来源随分块
   保留;低置信或 schema 不合法按页失败,不静默入库。
5. **模型调用留在控制面这一侧**。文档字节与作业由 apps/api 持有,通过内部
   令牌调用 apps/agent 的 vision 抽取端点;agent 仍不接数据库、不持有文档
   存储凭证,符合 ADR-002。provider 白名单、数据外发策略、页数/预算/
   保留策略由部署配置。
6. **先证明再切换**。以支持矩阵上的真实/公开语料建立基线,数字文档零
   回归、扫描件来源命中、表格/版式样例、失败关闭和成本同时达标后,再
   把新导入设为管理面默认;旧 `/system/document/upload` 的请求/响应字段
   和文本类行为保持兼容,Tesseract 删除后扫描件经旧入口显式失败并指向
   新导入,不静默回退。

## 后果

+ 正面:扫描件和复杂版式进入同一文档问答链路;引用可回到页/块;质量失败
  不再伪装成成功上传;成本只落在需要视觉处理的页面;模型供应商可替换。
+ 负面:上传从同步变成长任务,需要作业表、worker、状态查询、清理和
  启动恢复;多模态调用增加费用、延迟、外部数据边界和模型版本管理;
  需要新的真实语料评测,不能沿用纯文本 103 题的结论;Tesseract 删除后
  旧入口的扫描 PDF 显式失败,调用方需改用新导入。
+ 不改变:现有文档检索 RRF、稳定引用键、租户/数据源隔离和公开问答契约;
  父块窗口由 top-5 扩到 top-12 属检索质量调参,不改变引用键语义。旧文档不改写,
  新字段从新导入开始填充。

## 重开/升级条件

+ 支持矩阵之外的手写、低清、印章遮挡成为主需求,且现有 vision 基线不达标:
  重新评估专用文档 AI provider,不继续堆本地 OCR。
+ 多模态调用成本或延迟超出预定预算:先缩支持矩阵/页数,再考虑专用
  文档解析服务;不以降质静默换成本。
+ 需要跨页表格、图表数值、人工复核工作流:另立变更,不在本 ADR 中预建 UI。

## 参考

+ AWS Textract `StartDocumentAnalysis`:
  <https://docs.aws.amazon.com/textract/latest/dg/API_StartDocumentAnalysis.html>
+ AWS Textract 异步限制:
  <https://docs.aws.amazon.com/textract/latest/dg/limits-document.html>
+ Azure Document Intelligence Analyze 响应:
  <https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/concept/analyze-document-response>
+ Azure Document Intelligence Layout:
  <https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/layout>
+ Google Document AI Layout Parser:
  <https://docs.cloud.google.com/document-ai/docs/layout-parse-quickstart>
+ Google RAG Engine Layout Parser:
  <https://docs.cloud.google.com/gemini-enterprise-agent-platform/build/rag-engine/layout-parser-integration>
+ Adobe PDF Extract:
  <https://developer.adobe.com/document-services/docs/overview/pdf-extract-api/>
+ Unstructured PDF partitioning:
  <https://docs.unstructured.io/open-source/core-functionality/partitioning>
+ LlamaParse response format:
  <https://developers.llamaindex.ai/llamaparse/parse/guides/response-format/>

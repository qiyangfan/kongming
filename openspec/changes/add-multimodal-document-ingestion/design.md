# Design

## Context

### 当前文档链路

现有 `document-rag` 的入库是同步的:解析文件 → `chunk_document` 父子
分块 → 子块 embedding → 覆盖式写 `rag.documents`/`rag.document_chunks`。
PDF 只有 pypdf 文本层;无文本层时 Tesseract 回退为纯文本行。检索是
子块向量 + 全文 → RRF → 父块 top-5,引用键由父块主键派生。

这条链路对数字文本足够,对扫描件/表格/多栏有三个结构性缺口:

- Tesseract 没有版面结构,表格被拍平、阅读顺序可能错,且没有可靠置信度;
- 文档元数据只有 `block_count`,没有页数/解析方式/页级状态,无法告诉用户
  这份文档是否可信;
- 上传是同步请求,视觉逐页调用会超过合理请求时长,失败也无法恢复。

### 外部研究结论(大厂共同模式)

详见 `docs/adr/016-multimodal-doc-ingestion.md` 的链接与结论,摘要:

1. **文档模型优先于 OCR 文本**:Azure Layout 的输出是 pages/paragraphs/
   tables/figures/sections、阅读顺序、span/bounding region;Adobe 输出
   natural reading order + 表格单元格 + 图片;Google Layout Parser 直接
   产出 blocks 和 RAG 用 `chunked_document`。
2. **长文档走异步作业**:Textract 用 `StartDocumentAnalysis`/`JobId`/SNS;
   Azure 用 Operation-Location 轮询;LlamaParse 用 Parse Job。没有大厂
   把 3,000 页文档塞进一个同步 HTTP 响应。
3. **页级路由与配额**:Unstructured 在 fast/hi_res/ocr_only 间按文本可
   提取性路由;Textract/Azure/Document AI 都有页数、文件大小、并发/配额;
   Google RAG Engine 还限制 500 页/20MB 并限制解析请求速率。
4. **布局感知分块**:Google 的 layout parser 明确把布局块作为 RAG chunk
   的边界,并支持祖先标题;这比「OCR 全文再滑窗」更保语义。
5. **置信度/失败处理**:Azure 返回 word/selection/style confidence;
   Textract 返回 confidence;生产管线不会把低置信/空页静默当成功。
6. **安全/保留**:云厂商提供 KMS/CMEK、VPC/私有端点、结果保留期和批量
   接口;文档解析不是无边界外发。

本变更只取其中与孔明当前问题匹配的部分:页级路由、异步作业、结构化
页/块/表格、RAG 布局分块、失败关闭、配额/保留;不引入专用文档 AI
服务或独立 OCR 引擎。

## Goals / Non-Goals

**Goals:**

- 让支持矩阵内的扫描/混合版式文档进入现有文档问答链路,并保留页/块
  来源;
- 把多模态调用限制在需要的页面,避免对数字文本页逐页付费;
- 用异步作业和原子写入保证长任务可恢复、可取消、无半成品;
- 用真实/公开语料和支持矩阵证明质量,不把 `auto` 当成任意文档承诺。

**Non-Goals:**

- 不建设通用 OCR 引擎或通用文档 AI 平台;不承诺手写/低清/印章/任意
  版式质量;
- 不实现人工复核工作台、跨页表格合并、图表数据点抽取;
- 不引入对象存储、消息队列、独立 worker 服务或新图数据库;
- 不改变现有同步上传、检索、引用键和公开问答契约;
- 不在本变更重算存量文档或替换现有 103 题基线。

## Decisions

### D1 能力定位:通用文档理解,不是通用 OCR

本变更的主语是「文档」:页、块、表格、图片、阅读顺序、来源。OCR 只是
其中一个可能的抽取手段。Tesseract 的纯文本不是目标输出,也不能作为
vision 结果的成本预解析(见 D2)。

### D2 路由:文本层优先,vision 处理图像/复杂页;不做 Tesseract 级联

解析档:

- `auto`(默认):逐页尝试文本层;文本质量足够且页面不需要高保真时用
  现有文本解析;无文本/文本过短的页面渲染为图,走多模态结构化抽取。
  数字页不调用视觉模型。
- `visual`:整份文档逐页走多模态结构化抽取;用于数字 PDF 的表格/多栏、
  显式要求高保真的文档。成本由页数和文档预算控制,不隐式开启。

不把 Tesseract 放在 `auto` 里作为 vision 的前置层。理由:

- Tesseract 输出是纯文本,无法判断「表格/多栏是否读错」;升级信号不可靠;
- 多模态输出是结构化块,和 Tesseract 的文本行 schema 不同,无法复用;
- 级联会长期维护两条图像→文本路径、两套质量口径和两套失败语义。

Tesseract 只作为迁移窗口,不是新导入的降级档:不新增 Tesseract 开关,
不进入 `auto`/`visual`,vision 路径通过质量门槛后随本变更收口删除。
离线/air-gapped 部署若确有需求,另立变更做明确的本地解析形态,不预埋
一个长期布尔开关。

### D3 异步作业:Postgres 作业表 + API 进程 worker,不引入消息队列

新增 `rag.document_import_jobs`(UUID v7,tenant/datasource/文档名/
content_hash/mime/size/source_path/status/parser_profile/provider/
model/pages_total/pages_done/error_code/error_message/document_id/
created_by/created_at/updated_at/finished_at/attempt)。状态:

```text
QUEUED → RUNNING → SUCCEEDED
                  ↘ FAILED
QUEUED/RUNNING → CANCELLED
RUNNING(进程重启) → FAILED(INTERRUPTED),可显式重试
```

worker 是 api 进程内有界 asyncio 循环:按 `FOR UPDATE SKIP LOCKED` 领取
QUEUED 作业,当前作业逐页处理;`KM_DOC_IMPORT_CONCURRENCY` 限制并发。
启动时把本实例遗留 RUNNING 收敛为 FAILED/INTERRUPTED,不谎称完成。
没有消息队列符合当前技术栈;单节点部署是前提,多实例时必须共享源文件
存储或改为对象存储(另立 ADR/变更)。

原文件放 `var/document-imports/<tenant>/<job>/source`,页图/中间产物只在
临时目录;作业终态后按 `KM_DOC_IMPORT_RETENTION_SEC` 清理源文件,失败
详情保留供审计但不含原文/页图。作业的 tenant/datasource 再校一次,
防止跨租户 job id。

### D4 结构化契约:模型只抽取,不摘要;页/块/表格必须可校验

每页视觉端点返回:

```json
{
  "page_no": 1,
  "blocks": [
    {"type": "title", "text": "..."},
    {"type": "paragraph", "text": "..."},
    {"type": "table", "rows": [["列1", "列2"], ["值1", "值2"]],
     "caption": "..."}
  ],
  "confidence": 0.0
}
```

约束:

- `page_no` 必须等于请求页;块序号按阅读顺序;不允许跨页块;
- 只做转写/抽取,不做总结、补全、解释;原文没有的内容必须为空/失败;
- 表格保留行列,不能拼成一行文本;`figure` 只保留 caption/位置,不把
  模型生成的图片描述写进可引用正文;
- 输出过 Pydantic/JSON schema 校验;页/块/表格数量、单块长度、表格
  单元格数有上限;不合法即该页失败;
- `confidence` 若模型不返回则为 `null`,不伪造;首版不用未标定的置信度
  做自动阈值,质量由语料评测和失败关闭负责,后续再校准。

### D5 布局感知分块与引用

从页/块生成 `document_chunks`:

- 父块按标题/章节/段落组/表格组生成,子块在父块内滑窗;表格作为独立
  结构块,保留行列文本和表格标题;
- `rag.document_chunks` 增加 `page_start`/`page_end`/`block_seq`(可空,
  存量文档保持 null);`source_ref` 至少含文档名和页码/块标题;
- 稳定引用键仍由父块主键派生;RRF、父块 top-5、精排和引用净化不变;
- 表格文本用于召回,结构化 cells 保留供后续展示/评测,不在首版新增
  表格问答 UI。

### D6 模型边界:API 控制面调用 agent 内部 vision 端点

apps/api 持有文档字节、作业、provider 白名单和预算;apps/agent 提供
`/internal/document/vision-page`(名字以实现为准),接收单页图片和页号,
经现有模型注册表 `task="vision"` 调用多模态模型,返回 D4 JSON。调用带
内部令牌,agent 不接数据库、不拿文档存储凭证;符合 ADR-002。

选择 agent 侧调用而不是 API 直接接模型:复用已有模型注册、路由、限额、
用量与 vision 代码;API 只做文档编排,不复制 provider 逻辑。若未来
接入专用文档 AI provider,应在同一内部端口后加 adapter,而不是在
docparse 里分叉。

provider 未配置/不在出口白名单/模型不可用时,页失败 → 作业 FAILED,
不回退 Tesseract、不静默降质。provider 只接受部署白名单中的主机;
页图/文本不得写日志正文。

### D7 API 与兼容:新增异步导入,旧上传保持逐字不变

新增(名称以实现为准):

- `POST /system/document/imports`(multipart + datasource_key + 可选
  `parse_profile=auto|visual`)→ 202 `{job_id,status}`;
- `GET /system/document/imports/{job_id}` → 状态/页进度/错误/document_id;
- `GET /system/document/imports?datasource_key=...` → 管理台作业列表;
- `POST /system/document/imports/{job_id}/cancel` → 取消排队/运行作业;
- 权限复用 `system:document:manage`;tenant/datasource 校验与现有文档
  管理端点同源。

`POST /system/document/upload`、`DocUploadOut`、`GET /documents` 的请求/
响应字段保持不变;`DocumentItemOut` 只做可选字段追加(page_count/
parse_profile 等,旧客户端忽略)。文本/Markdown/DOCX 走旧入口的行为
不变;Tesseract 删除后,扫描 PDF 经旧入口 SHALL 返回可行动错误并指向
新导入,不静默回退或空文本入库。OpenAPI 产物按 ADR-005 重新生成。
管理台在 capability 开启时用新导入;关闭/不可用时仍可回退旧上传。

### D8 管理台:作业进度而不是假装同步完成

知识文档区改为:

- 选择文件 → 创建导入 → 立即显示 job 卡片;
- 每 2s 轮询状态,终态停止;显示 QUEUED/RUNNING/`pages_done/pages_total`
  或 FAILED 的可行动错误(provider 未配置、页数超限、schema 失败等);
- 成功后刷新文档列表,显示页数/解析档;失败可重试(复用保留源文件)或
  删除作业;
- 旧上传保留在兼容入口,不新增第二套文档列表;
- 移动端使用共享 DataView/对话框标准件,不新增页面骨架。

### D9 质量、成本与上线闸

先建支持矩阵和 baseline,再决定默认:

| 类别 | v1 支持 | 处理 |
| --- | --- | --- |
| Markdown/TXT/DOCX 文本 | 是 | 现有解析，零视觉调用 |
| 数字 PDF 简单文本 | 是 | 现有文本层，零视觉调用 |
| 扫描/混合 PDF（机器印刷、可读） | 是 | `auto` 对无文本页 vision |
| 数字 PDF 表格/多栏 | 有条件 | `visual` 整份 vision |
| 手写/低清/印章遮挡 | 不作质量承诺 | 失败或人工重扫 |
| 跨页表格/图表数值 | 否 | 后续变更 |

预登记门槛(实施前用同一评估栈锁定具体数值):

- 数字文档 103 个题面来源命中不回归(维持 103/103 或既有基线);
- 支持矩阵内扫描语料来源命中 ≥90%(建议值,基线后锁定);
- 表格样例单元格准确率 ≥90%(建议值,基线后锁定);
- 不支持/低质量输入必须显式失败,不能以空文本/编造表格入库;
- 页均成本、作业 p95 延迟、失败率在预算内;超预算先缩矩阵,不静默降质。

语料:公开可引用 PDF(含表格/多栏)、公开文档渲染的扫描/噪声/旋转样本、
少量真实租户同形态样本(经授权);标注与评审记录写明来源/版本/是否人工
评审。不能仅用合成干净扫描件宣称通用能力。

### D10 数据迁移与回滚

- 新 Alembic 迁移(当前 head 0076)新增:
  - `rag.document_import_jobs`(状态 VARCHAR+CHECK,租户/数据源索引);
  - `rag.document_pages`(document_id,page_no,parser,status,layout_json,
    confidence,source_sha,created_at;文档删除级联);
  - `rag.document_chunks` 增 `page_start/page_end/block_seq`(可空);
  - `rag.documents` 增 `page_count/parse_profile/parser_version`(可空)。
- 存量文档不迁移,不重算 embedding;新字段 null 即旧形态。
- 开关关闭/新导入失败时仍走旧上传与旧检索;新表可保留。
- 作业写入与文档替换以事务边界保证:先完成所有页并校验,再一次性
  replace;任何页失败不 replace 旧文档。

## Alternatives Considered

### A. 继续 Tesseract 级联到 vision

表面省成本,实际不可行:Tesseract 不提供可靠的版式错误信号,文本行不能
复用为结构化输出;会造成双路径、双质量口径和难以解释的失败。否决。

### B. 所有 PDF 页面都走多模态

最简单、版式最好,但对数字文本页逐页付费,成本/延迟不可接受,且没有必要。
仅作为显式 `visual` 档,不作默认。

### C. 直接接 Textract/Document AI/Adobe

质量与结构成熟,但需要云凭证、对象存储/异步回调、数据外发和供应商
锁定;本项目已有 agent 模型注册与 vision 能力。首版复用 vision,保留
内部 vision 端口的 provider adapter 作为未来替换点;不接专用服务。

### D. 本地 Docling/Unstructured hi_res

可做布局分析,但引入较重本地模型/依赖,仍不能替代多模态对手写/低清
的理解;若未来需要离线、无外发部署,再以独立 ADR 评估,不预埋。

### E. 同步请求内逐页 vision

实现最短,但 20+ 页必然请求超时,且无法取消/重试/恢复;与生产上传
体验冲突。否决。

## Risks / Trade-offs

- [模型幻觉/表格编造] → 只允许抽取式 prompt;schema/表格单元格校验;
  失败页使整份作业失败;不以模型生成描述进引用正文。
- [作业中断/半成品] → 先写页结果,全部成功后原子 replace;启动恢复把
  RUNNING 收敛 FAILED;失败不覆盖旧文档。
- [成本失控] → auto 跳过数字页;visual 显式;页数/并发/日预算/超时;
  失败不自动重试无限次。
- [数据外发] → provider 白名单/部署策略;页图/原文不写日志;临时文件
  保留期;不把敏感文档默认送第三方。
- [多实例本地文件不可见] → 首版单节点前提;多实例需共享存储/对象存储,
  另立变更;不假装已支持集群。
- [质量门槛主观] → 支持矩阵+预登记语料/指标;不达标不设默认;数字
  文档 103 题零回归是硬闸。
- [旧上传与新导入双路径] → 旧接口仅兼容,管理台切换新入口;vision
  验收后在收口任务删除 Tesseract,不保留双路径默认形态。

## Migration Plan

1. 建表/列(0077),默认开关关闭;旧路径零行为变化。
2. 接入 agent vision 端点与 fake provider 测试;作业状态/租户/取消/
   重启恢复测试先行。
3. 管理台接入导入作业,旧上传保留回退。
4. 支持矩阵语料 baseline;通过 D9 门槛后,评估租户/管理面开启默认。
5. 记录页均成本、p95、失败分类;若任一硬闸不达标,保持关闭或缩矩阵。
6. 通过后删除 Tesseract 主链路(同变更收口):移除 docparse OCR 回退、
   `KM_DOC_OCR_*`、镜像 tesseract 包和 OCR 专项测试;保留 poppler/
   pdftoppm;不改存量文档。

## Open Questions

- 具体 vision 模型与页 PNG DPI/压缩参数(需用表格/小字样本标定);
- 表格在 RAG 中的文本表示(Markdown/HTML/单元格三元组)是否影响召回,
  用同一表格题集 A/B;
- `auto` 对“数字 PDF 表格页”的自动识别是否可靠;首版先以 `visual`
  显式承载,避免不可解释的隐式成本;
- 是否需要页级人工复核入口;首版失败即整份失败,不做半成品;
- 多实例/对象存储的部署形态何时需要,按真实部署证据另立变更。

## References

- AWS Textract `StartDocumentAnalysis`:
  <https://docs.aws.amazon.com/textract/latest/dg/API_StartDocumentAnalysis.html>
- AWS Textract 异步限制:
  <https://docs.aws.amazon.com/textract/latest/dg/limits-document.html>
- Azure Document Intelligence Analyze 响应:
  <https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/concept/analyze-document-response>
- Azure Document Intelligence Layout:
  <https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/layout>
- Google Document AI Layout Parser:
  <https://docs.cloud.google.com/document-ai/docs/layout-parse-quickstart>
- Google RAG Engine Layout Parser:
  <https://docs.cloud.google.com/gemini-enterprise-agent-platform/build/rag-engine/layout-parser-integration>
- Adobe PDF Extract:
  <https://developer.adobe.com/document-services/docs/overview/pdf-extract-api/>
- Unstructured PDF partitioning:
  <https://docs.unstructured.io/open-source/core-functionality/partitioning>
- LlamaParse response format:
  <https://developers.llamaindex.ai/llamaparse/parse/guides/response-format/>
- LlamaParse limits:
  <https://developers.llamaindex.ai/llamaparse/general/limitations/>
- 决策:`docs/adr/016-multimodal-doc-ingestion.md`

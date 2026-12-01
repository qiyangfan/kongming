# 公开扫描语料（public_scan）

来源：`corpus_k8s/`（Kubernetes 中文文档，CC BY 4.0；归属见
`corpus_k8s/NOTICE.txt`）与本仓合成价目表（CC0）。

生成：`build_scan_corpus.py` 生成数字 HTML，Chrome headless 打印为 PDF；
`pdftoppm -r 150` 渲染，ImageMagick 做轻微旋转/噪声，`cupsfilter` 回封为
无文本层扫描 PDF；混合页由数字页与扫描页合并。

评审状态：**AI/程序复核，未经人工领域评审**。本语料用于支持矩阵、页级
路由、来源定位、表格结构、失败关闭和成本/延迟验收，不宣称通用 OCR 或
生产级人工标注语料。

| 文件 | 形态 | 用途 |
|---|---|---|
| `pod_text.pdf` | 数字文本 | 单页事实问答 |
| `pod_scan.pdf` | 扫描（轻微旋转） | auto→vision |
| `deploy_text.pdf` | 数字文本 | 多跳数字事实 |
| `deploy_scan.pdf` | 扫描（噪声） | auto→vision |
| `hpa_text.pdf` | 数字文本 | 单页事实 |
| `hpa_scan.pdf` | 扫描（旋转） | auto→vision |
| `endpoint_text.pdf` | 数字文本 | 单页事实 |
| `endpoint_scan.pdf` | 扫描（噪声） | auto→vision |
| `multicolumn.pdf` | 双栏数字 | visual 档 |
| `table_digital.pdf` | 数字表格 | 表格行列 |
| `table_scan.pdf` | 扫描表格（旋转/噪声） | 表格视觉抽取 |
| `mixed_text_scan.pdf` | 数字页+扫描页 | auto 混合路由 |

生成脚本和 manifest 均在 `public_scan/`；`manifest.json` 是题目、期望值和
来源的单一清单。报告见 `reports/scan-corpus-2026-11-30.json` 与
`public_scan/REVIEW.md`。

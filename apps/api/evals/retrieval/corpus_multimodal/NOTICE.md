# 多模态文档 lab 语料

本目录用于支持矩阵与页级导入回归，不宣称生产 OCR 能力。

| 文件 | 来源/生成 | 许可/评审 |
| --- | --- | --- |
| `digital.txt` | 本仓测试文本（数字/表格样例） | CC0；AI 复核，未经人工领域评审 |
| `scan_table.pdf` | 由 `digital.txt` 经 `cupsfilter` 生成数字页、`pdftoppm` 渲染、`cupsfilter` 回封为单页扫描 | CC0；AI 复核，未经人工领域评审 |
| `scan_text.pdf` | 复制自 `apps/api/tests/fixtures/scan_ascii.pdf`（无文本层） | 项目测试夹具；AI 复核，未经人工领域评审 |
| `k8s_page.pdf` | 从 Kubernetes 中文文档 `corpus_k8s/Pod.md` 截取前 40 行，经 `cupsfilter` 生成数字 PDF | 原文 CC BY 4.0（Kubernetes Documentation）；AI 复核，未经人工领域评审 |
| `k8s_scan.pdf` | 由 `k8s_page.pdf` 经 `pdftoppm` 渲染、`cupsfilter` 回封为扫描页 | 同 `k8s_page.pdf`；AI 复核，未经人工领域评审 |

生成参数：`pdftoppm -r 150/200 -png`，`cupsfilter` 默认纸张；未做噪声/旋转增强。
这些样本只用于 `auto/visual` 路由、页/块引用、表格行列保持和失败关闭验收；
不替代真实租户扫描件或人工领域评审。

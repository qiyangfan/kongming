"""生成公开文档扫描语料:数字 PDF、扫描 PDF、表格、多栏、混合页。

来源是 corpus_k8s/Kubernetes 中文文档(CC BY 4.0)与本仓合成表格(CC0);
使用 Chrome 打印数字 PDF,pdftoppm 渲染,ImageMagick 做轻微旋转/噪声,
cupsfilter 回封为无文本层扫描 PDF。产物与 manifest 写入 corpus_multimodal/public_scan。
"""

from __future__ import annotations

import html
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from pypdf import PdfWriter

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "evals/retrieval/corpus_k8s"
OUT = Path(__file__).resolve().parent / "corpus_multimodal/public_scan"
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
PDFTOPPM = shutil.which("pdftoppm") or ""
CUPSFILTER = shutil.which("cupsfilter") or ""
MAGICK = shutil.which("magick") or ""


def _source_lines(name: str, needle: str, *, before: int = 2, after: int = 8) -> str:
    """从公开文档截取命中行附近文本;找不到即失败,防止语料漂移。"""
    lines = (CORPUS / name).read_text(encoding="utf-8").splitlines()
    idx = next((i for i, line in enumerate(lines) if needle in line), None)
    if idx is None:
        raise SystemExit(f"source fact not found: {name}: {needle}")
    return "\n".join(lines[max(0, idx - before) : idx + after]).strip()


def _html(title: str, paras: list[str], *, columns: int = 1, table: str = "") -> str:
    body = "".join(f"<p>{html.escape(p)}</p>" for p in paras)
    style = (
        "body{font-family:'PingFang SC','Noto Sans CJK SC',sans-serif;"
        "font-size:13px;line-height:1.55;margin:28px}"
        "h1{font-size:22px}table{border-collapse:collapse;margin-top:12px}"
        "td,th{border:1px solid #333;padding:5px 10px}"
        f".cols{{column-count:{columns};column-gap:28px}}"
        "@page{size:A4;margin:18mm}"
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style>{style}</style></head><body><h1>{html.escape(title)}</h1>"
        f"<div class='cols'>{body}{table}</div></body></html>"
    )


def _print_pdf(html_text: str, out: Path) -> None:
    """Chrome headless 打印 HTML 为带文本层 PDF。"""
    if not CHROME.exists():
        raise SystemExit("Google Chrome 不存在,无法生成数字 PDF")
    if not PDFTOPPM or not CUPSFILTER or not MAGICK:
        raise SystemExit("缺 pdftoppm/cupsfilter,无法生成扫描 PDF")
    with tempfile.TemporaryDirectory(prefix="km-scan-") as tmp:
        src = Path(tmp) / "doc.html"
        src.write_text(html_text, encoding="utf-8")
        subprocess.run(  # noqa: S603 - 固定参数,无用户输入
            [
                str(CHROME),
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--no-pdf-header-footer",
                f"--print-to-pdf={out}",
                src.as_uri(),
            ],
            check=True,
            capture_output=True,
            text=True,
        )


def _scan(pdf: Path, out: Path, *, rotate: float = 0.0, noise: bool = False) -> None:
    """数字 PDF → 单页 PNG → 可选旋转/噪声 → 无文本层扫描 PDF。"""
    with tempfile.TemporaryDirectory(prefix="km-scan-img-") as tmp:
        stem = Path(tmp) / "page"
        subprocess.run(  # noqa: S603
            [PDFTOPPM, "-r", "180", "-png", "-singlefile", str(pdf), str(stem)],
            check=True,
            capture_output=True,
        )
        image = stem.with_suffix(".png")
        if rotate or noise:
            args = ["magick", str(image)]
            if noise:
                args += ["-attenuate", "0.04", "+noise", "Gaussian"]
            if rotate:
                args += ["-background", "white", "-rotate", str(rotate)]
            args.append(str(image))
            subprocess.run(args, check=True, capture_output=True)  # noqa: S603
        jpg = stem.with_suffix(".jpg")
        subprocess.run(  # noqa: S603
            [MAGICK, str(image), "-colorspace", "Gray", "-quality", "80", str(jpg)],
            check=True,
            capture_output=True,
        )
        with out.open("wb") as fh:
            subprocess.run(  # noqa: S603
                [CUPSFILTER, "-m", "application/pdf", "-i", "image/jpeg", str(jpg)],
                check=True,
                stdout=fh,
                stderr=subprocess.DEVNULL,
            )


def _merge(parts: list[Path], out: Path) -> None:
    """合并多份 PDF(用于数字页+扫描页混合文档)。"""
    writer = PdfWriter()
    for part in parts:
        writer.append(str(part))
    with out.open("wb") as fh:
        writer.write(fh)


def _table_html() -> str:
    return (
        "<table><tr><th>型号</th><th>押金</th><th>数量</th></tr>"
        "<tr><td>Alpha</td><td>700 元</td><td>3</td></tr>"
        "<tr><td>Beta</td><td>900 元</td><td>5</td></tr>"
        "<tr><td>Gamma</td><td>1200 元</td><td>2</td></tr></table>"
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    pod = _source_lines("Pod.md", "最小的可部署的计算单元")
    deploy = _source_lines("Deployments.md", "最大峰值")
    hpa = _source_lines("Pod 水平自动扩缩.md", "默认间隔为 15 秒")
    endpoint = _source_lines("EndpointSlice.md", "IP 地址簇")

    digital: list[tuple[str, str, list[str], int]] = [
        ("pod_text.pdf", "Pod 基础（数字文本）", [pod], 1),
        ("deploy_text.pdf", "Deployment 滚动更新（数字文本）", [deploy], 1),
        ("hpa_text.pdf", "HPA 同步间隔（数字文本）", [hpa], 1),
        ("endpoint_text.pdf", "EndpointSlice（数字文本）", [endpoint], 1),
        ("multicolumn.pdf", "双栏公开文档（数字多栏）", [pod, endpoint], 2),
    ]
    for name, title, paras, cols in digital:
        _print_pdf(_html(title, paras, columns=cols), OUT / name)

    _print_pdf(
        _html(
            "门店设备价目（合成表格）",
            ["以下为合成价目表，仅用于表格结构验收。"],
            table=_table_html(),
        ),
        OUT / "table_digital.pdf",
    )
    for name, source, rotate, noise in [
        ("pod_scan.pdf", "pod_text.pdf", 0.3, False),
        ("deploy_scan.pdf", "deploy_text.pdf", 0.0, True),
        ("hpa_scan.pdf", "hpa_text.pdf", 0.5, False),
        ("endpoint_scan.pdf", "endpoint_text.pdf", 0.2, True),
        ("table_scan.pdf", "table_digital.pdf", 0.4, True),
    ]:
        _scan(OUT / source, OUT / name, rotate=rotate, noise=noise)

    _merge([OUT / "pod_text.pdf", OUT / "endpoint_scan.pdf"], OUT / "mixed_text_scan.pdf")

    manifest = {
        "source": "corpus_k8s (Kubernetes 中文文档, CC BY 4.0) + 合成价目表 (CC0)",
        "generation": (
            "Chrome headless → PDF; pdftoppm 150dpi; ImageMagick 旋转/噪声; cupsfilter 无文本层"
        ),
        "review": "AI/程序复核,未经人工领域评审",
        "documents": [
            {
                "file": "pod_text.pdf",
                "profile": "upload",
                "question": "Pod 是 Kubernetes 中最小的什么单元?",
                "expected": "最小的可部署的计算单元",
            },
            {
                "file": "pod_scan.pdf",
                "profile": "auto",
                "question": "Pod 是 Kubernetes 中最小的什么单元?",
                "expected": "最小的可部署的计算单元",
            },
            {
                "file": "deploy_text.pdf",
                "profile": "upload",
                "question": "Deployment 滚动更新默认最大峰值是多少?",
                "expected": "25%",
            },
            {
                "file": "deploy_scan.pdf",
                "profile": "auto",
                "question": "Deployment 滚动更新默认最大峰值是多少?",
                "expected": "25%",
            },
            {
                "file": "hpa_text.pdf",
                "profile": "upload",
                "question": "HPA 控制回路默认同步间隔是多少?",
                "expected": "15 秒",
            },
            {
                "file": "hpa_scan.pdf",
                "profile": "auto",
                "question": "HPA 控制回路默认同步间隔是多少?",
                "expected": "15 秒",
            },
            {
                "file": "endpoint_text.pdf",
                "profile": "upload",
                "question": "EndpointSlice 按什么把网络端点组织在一起?",
                "expected": "IP 地址簇",
            },
            {
                "file": "endpoint_scan.pdf",
                "profile": "auto",
                "question": "EndpointSlice 按什么把网络端点组织在一起?",
                "expected": "IP 地址簇",
            },
            {
                "file": "multicolumn.pdf",
                "profile": "visual",
                "question": "Pod 最小的可部署单元是什么?",
                "expected": "最小的可部署的计算单元",
            },
            {
                "file": "table_digital.pdf",
                "profile": "upload",
                "question": "价目表中 Alpha 的押金和数量是多少?",
                "expected": "700",
                "cells": ["型号", "押金", "数量", "Alpha", "700 元", "3", "Beta", "900 元", "5"],
            },
            {
                "file": "table_scan.pdf",
                "profile": "auto",
                "question": "价目表中 Alpha 的押金和数量是多少?",
                "expected": "700",
                "cells": ["型号", "押金", "数量", "Alpha", "700 元", "3", "Beta", "900 元", "5"],
            },
            {
                "file": "mixed_text_scan.pdf",
                "profile": "auto",
                "question": "EndpointSlice 按什么把网络端点组织在一起?",
                "expected": "IP 地址簇",
            },
        ],
    }
    (OUT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"written {OUT} ({len(manifest['documents'])} docs)")


if __name__ == "__main__":
    main()

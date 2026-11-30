"""文档格式回归:Markdown 表格 / DOCX 表格 / PDF 文本层 / 扫描件 OCR / 长文档。

评估栈已启动时运行:
  KM_EVAL_API_BASE=http://127.0.0.1:18000 KM_EVAL_ACCESS_TOKEN=... \
    apps/api/.venv/bin/python apps/api/evals/retrieval/format_qa.py
测试入口见 `evals/retrieval/test_format_qa.py`;上传的临时文档在结束时删除。
"""
# pyright: reportPrivateUsage=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import asyncio
import io
import os
from pathlib import Path

import docx
import httpx
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"


def make_docx() -> bytes:
    d = docx.Document()
    d.add_paragraph("DOCX 设备价目")
    t = d.add_table(rows=2, cols=3)
    for row, vals in enumerate(
        (("型号", "押金", "支持码"), ("DOCX 机型 Beta", "900 元", "DOCX-T5"))
    ):
        for col, val in enumerate(vals):
            t.cell(row, col).text = val
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def make_pdf() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=320, height=200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 12 Tf 20 150 Td (PDF Device: PDF Model Gamma) Tj "
        b"0 -20 Td (Support code: PDF-X7-2026) Tj "
        b"0 -20 Td (Deposit: 800 CNY) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def make_long_md() -> str:
    parts = ["# 归档文件"]
    for i in range(1, 121):
        parts.append(f"## 第 {i} 节")
        parts.append("这是归档文件的普通说明段落，用于形成长文档的多个父块。" * 3)
    parts.append("## 结尾")
    parts.append("设备编码 LONG-9988 的押金为 1234 元，支持码为 LONG-X9。")
    return "\n\n".join(parts)


def make_table_md() -> str:
    return (
        "# 门店设备价目\n\n## 租赁设备\n\n"
        "| 型号 | 押金 | 支持码 |\n|---|---|---|\n"
        "| 表格机型 Alpha | 700 元 | TABLE-X9 |\n"
    )


DOCS: list[tuple[str, bytes, str, str, str]] = [
    (
        "格式-表格.md",
        make_table_md().encode(),
        "text/markdown",
        "表格价目里表格机型 Alpha 的支持码是什么?",
        "TABLE-X9",
    ),
    (
        "格式-DOCX.docx",
        make_docx(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "DOCX 价目表里 DOCX 机型 Beta 的支持码是什么?",
        "DOCX-T5",
    ),
    (
        "格式-PDF.pdf",
        make_pdf(),
        "application/pdf",
        "PDF 设备文档里 PDF Model Gamma 的支持码是什么?",
        "PDF-X7-2026",
    ),
    (
        "格式-扫描件.pdf",
        (_FIXTURES / "scan_ascii.pdf").read_bytes(),
        "application/pdf",
        "格式-扫描件.pdf 里的设备编码是什么?",
        "PDF-2026",
    ),
    (
        "格式-长文档.md",
        make_long_md().encode(),
        "text/markdown",
        "长文档里 LONG-9988 的押金是多少?",
        "1234 元",
    ),
]


async def _import_scan(
    c: httpx.AsyncClient, headers: dict[str, str], name: str, content: bytes, mime: str
) -> tuple[str | None, str | None]:
    """扫描件走异步导入并轮询终态;返回 (document_id, 失败描述)。"""
    r = await c.post(
        "/system/document/imports",
        headers=headers,
        files={"file": (name, content, mime)},
        data={"datasource_key": "default", "parse_profile": "auto"},
    )
    print(name, "import", r.status_code, r.text[:200])
    if r.status_code != 202:
        return None, f"{name}: 导入 HTTP {r.status_code} {r.text[:200]}"
    job_id = str(r.json()["job_id"])
    job: dict[str, object] = {}
    for _ in range(120):
        got = await c.get(f"/system/document/imports/{job_id}", headers=headers)
        job = got.json() if got.status_code == 200 else {}
        if job.get("status") in ("SUCCEEDED", "FAILED", "CANCELLED"):
            break
        await asyncio.sleep(1)
    if job.get("status") != "SUCCEEDED" or not job.get("document_id"):
        return None, f"{name}: 导入未成功 {job}"
    return str(job["document_id"]), None


async def run_format_qa(c: httpx.AsyncClient, headers: dict[str, str]) -> list[str]:
    """上传每种格式并核验检索/问答;返回失败描述,空列表即全部通过。"""
    failures: list[str] = []
    ids: list[str] = []
    try:
        for name, content, mime, question, expect in DOCS:
            if name == "格式-扫描件.pdf":
                doc_id, err = await _import_scan(c, headers, name, content, mime)
                if err is not None:
                    failures.append(err)
                    continue
                ids.append(str(doc_id))
            else:
                r = await c.post(
                    "/system/document/upload",
                    headers=headers,
                    files={"file": (name, content, mime)},
                    data={"datasource_key": "default"},
                )
                print(name, "upload", r.status_code, r.text[:200])
                if r.status_code != 200:
                    failures.append(f"{name}: 上传 HTTP {r.status_code} {r.text[:200]}")
                    continue
                ids.append(str(r.json()["doc_id"]))
            probe = await c.get(
                "/system/document/retrieval-probe",
                headers=headers,
                params={"datasource_key": "default", "question": question, "parent_top_k": 5},
            )
            parents = probe.json().get("parents") if probe.status_code == 200 else []
            hit = any(expect in str(p.get("content", "")) for p in parents or [])
            print(
                "  probe",
                probe.status_code,
                "snippet_hit",
                hit,
                "top",
                [p.get("doc_name") for p in (parents or [])[:3]],
            )
            if not hit:
                failures.append(f"{name}: 检索父块未包含 {expect}")
            body = (
                await c.post(
                    "/chat/query", headers=headers, json={"question": question, "persist": False}
                )
            ).json()
            summary = str(body.get("summary") or "")
            sources = [s.get("source_ref") for s in body.get("sources") or []]
            print(
                "  answer",
                body.get("success"),
                body.get("verdict"),
                "expect",
                expect in summary,
                "sources",
                sources[:3],
            )
            print("  summary", summary[:240])
            if not body.get("success") or expect not in summary:
                failures.append(f"{name}: 回答未包含 {expect}(success={body.get('success')})")
    finally:
        for doc_id in ids:
            r = await c.delete(f"/system/document/documents/{doc_id}", headers=headers)
            print("cleanup", doc_id, r.status_code)
    return failures


async def main() -> None:
    api = os.environ.get("KM_EVAL_API_BASE", "http://127.0.0.1:18000")
    token = os.environ.get("KM_EVAL_ACCESS_TOKEN", "").strip()
    if not token:
        raise SystemExit("缺 KM_EVAL_ACCESS_TOKEN")
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=api, timeout=180.0, trust_env=False) as c:
        failures = await run_format_qa(c, headers)
    if failures:
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    asyncio.run(main())

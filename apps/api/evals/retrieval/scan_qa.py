"""公开扫描语料端到端验收:上传/导入→检索→问答→表格单元格。

运行(需要评估栈、vision 路由和真实 token):
  KM_EVAL_API_BASE=http://127.0.0.1:18000 KM_EVAL_ACCESS_TOKEN=... \
    apps/api/.venv/bin/python apps/api/evals/retrieval/scan_qa.py
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import re
import statistics
import time
from pathlib import Path
from typing import Any, cast

import httpx

ROOT = Path(__file__).resolve().parent
CORPUS = ROOT / "corpus_multimodal/public_scan"
REPORT = ROOT / "reports/scan-corpus-2026-11-30.json"


def _norm(text: str) -> str:
    """去空白/常见标点,仅用于表格单元格和短答案比对。"""
    return re.sub(r"[\s,，。.;；:：|]+", "", text).lower()


async def _upload(
    c: httpx.AsyncClient, headers: dict[str, str], path: Path
) -> tuple[str | None, str | None]:
    content = await asyncio.to_thread(path.read_bytes)
    r = await c.post(
        "/system/document/upload",
        headers=headers,
        files={"file": (path.name, content, "application/pdf")},
        data={"datasource_key": "default"},
    )
    if r.status_code != 200:
        return None, f"upload {r.status_code}: {r.text[:160]}"
    return str(r.json()["doc_id"]), None


async def _import(
    c: httpx.AsyncClient,
    headers: dict[str, str],
    path: Path,
    profile: str,
) -> tuple[dict[str, Any] | None, str | None]:
    content = await asyncio.to_thread(path.read_bytes)
    r = await c.post(
        "/system/document/imports",
        headers=headers,
        files={"file": (path.name, content, "application/pdf")},
        data={"datasource_key": "default", "parse_profile": profile},
    )
    if r.status_code != 202:
        return None, f"import {r.status_code}: {r.text[:160]}"
    job_id = str(r.json()["job_id"])
    for _ in range(180):
        got = await c.get(f"/system/document/imports/{job_id}", headers=headers)
        if got.status_code != 200:
            return None, f"job {job_id} HTTP {got.status_code}"
        job = cast("dict[str, Any]", got.json())
        if job.get("status") in ("SUCCEEDED", "FAILED", "CANCELLED"):
            if job.get("status") != "SUCCEEDED" or not job.get("document_id"):
                return job, f"job {job['status']}: {job.get('error_message')}"
            return job, None
        await asyncio.sleep(1)
    return None, f"job {job_id} timeout"


async def _probe(
    c: httpx.AsyncClient, headers: dict[str, str], question: str
) -> list[dict[str, Any]]:
    r = await c.get(
        "/system/document/retrieval-probe",
        headers=headers,
        params={"datasource_key": "default", "question": question, "parent_top_k": 12},
    )
    if r.status_code != 200:
        return []
    return cast("list[dict[str, Any]]", r.json().get("parents") or [])


async def _chunks(
    c: httpx.AsyncClient, headers: dict[str, str], doc_id: str
) -> list[dict[str, Any]]:
    r = await c.get(f"/system/document/documents/{doc_id}/chunks", headers=headers)
    return cast("list[dict[str, Any]]", r.json()) if r.status_code == 200 else []


async def run_scan_qa() -> dict[str, Any]:
    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    api = os.environ.get("KM_EVAL_API_BASE", "http://127.0.0.1:18000")
    token = os.environ.get("KM_EVAL_ACCESS_TOKEN", "").strip()
    if not token:
        raise SystemExit("缺 KM_EVAL_ACCESS_TOKEN")
    headers = {"Authorization": f"Bearer {token}", "X-Tenant-Id": "default"}
    rows: list[dict[str, Any]] = []
    async with httpx.AsyncClient(base_url=api, timeout=240.0, trust_env=False) as c:
        for item in cast("list[dict[str, Any]]", manifest["documents"]):
            path = CORPUS / str(item["file"])
            started = time.monotonic()
            job: dict[str, Any] | None = None
            try:
                if item["profile"] == "upload":
                    doc_id, err = await _upload(c, headers, path)
                else:
                    job, err = await _import(c, headers, path, str(item["profile"]))
                    doc_id = str(job["document_id"]) if job and job.get("document_id") else None
                duration_ms = int((time.monotonic() - started) * 1000)
                if err or not doc_id:
                    rows.append(
                        {
                            "file": item["file"],
                            "profile": item["profile"],
                            "ok": False,
                            "error": err or "no document_id",
                            "duration_ms": duration_ms,
                        }
                    )
                    continue
                parents = await _probe(c, headers, str(item["question"]))
                parent_text = "\n".join(str(p.get("content") or "") for p in parents)
                source_hit = _norm(str(item["expected"])) in _norm(parent_text)
                chunks = await _chunks(c, headers, doc_id)
                chunk_text = "\n".join(str(row.get("content") or "") for row in chunks)
                cells = [str(x) for x in cast("list[object]", item.get("cells") or [])]
                cell_hit = (
                    sum(1 for cell in cells if _norm(cell) in _norm(chunk_text)) / len(cells)
                    if cells
                    else None
                )
                answer = await c.post(
                    "/chat/query",
                    headers=headers,
                    json={"question": item["question"], "persist": False},
                )
                body = cast("dict[str, Any]", answer.json()) if answer.status_code == 200 else {}
                summary = str(body.get("summary") or "")
                answer_hit = _norm(str(item["expected"])) in _norm(summary)
                sources = [
                    str(s.get("source_ref"))
                    for s in cast("list[dict[str, Any]]", body.get("sources") or [])
                ]
                ok = bool(source_hit and answer_hit and (cell_hit is None or cell_hit >= 0.9))
                rows.append(
                    {
                        "file": item["file"],
                        "profile": item["profile"],
                        "ok": ok,
                        "doc_id": doc_id,
                        "pages": job.get("pages_total") if job else None,
                        "duration_ms": duration_ms,
                        "source_hit": source_hit,
                        "answer_hit": answer_hit,
                        "cell_hit": cell_hit,
                        "answer_status": body.get("verdict"),
                        "sources": sources[:5],
                        "summary": summary[:500],
                    }
                )
                await c.delete(f"/system/document/documents/{doc_id}", headers=headers)
            except Exception as exc:  # noqa: BLE001  # 单文档失败继续,报告逐条留痕
                rows.append(
                    {
                        "file": item["file"],
                        "profile": item["profile"],
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
        # 失败路径也清理(尽力)
        for row in rows:
            if row.get("doc_id"):
                with contextlib.suppress(Exception):
                    await c.delete(f"/system/document/documents/{row['doc_id']}", headers=headers)
    table_rows = [r["cell_hit"] for r in rows if r.get("cell_hit") is not None]
    durations = sorted(r["duration_ms"] for r in rows if r.get("duration_ms"))
    passed = [r for r in rows if r.get("ok")]
    p95 = durations[math.ceil(len(durations) * 0.95) - 1] if durations else None
    report = {
        "corpus": str(CORPUS),
        "review": "AI/程序复核,未经人工领域评审",
        "total": len(rows),
        "passed": len(passed),
        "source_hit_rate": sum(1 for r in rows if r.get("source_hit")) / len(rows),
        "answer_hit_rate": sum(1 for r in rows if r.get("answer_hit")) / len(rows),
        "table_cell_accuracy": (sum(table_rows) / len(table_rows)) if table_rows else None,
        "p50_duration_ms": statistics.median(durations) if durations else None,
        "p95_duration_ms": p95,
        "rows": rows,
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps({k: v for k, v in report.items() if k != "rows"}, ensure_ascii=False, indent=2)
    )
    for row in rows:
        print(
            row["file"],
            "ok=" + str(row.get("ok")),
            "source=" + str(row.get("source_hit")),
            "answer=" + str(row.get("answer_hit")),
            "cells=" + str(row.get("cell_hit")),
            "ms=" + str(row.get("duration_ms")),
        )
    return report


if __name__ == "__main__":
    asyncio.run(run_scan_qa())

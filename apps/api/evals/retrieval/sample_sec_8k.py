"""采样 SEC EDGAR 8-K 语料(公共领域;robots 明确 Allow /Archives/edgar/data)。

只读抓取,带声明 User-Agent、每次请求间隔 GAP 秒(缺省 1.5,约 0.7 请求/秒);
产物写仓库外,不入库。
保留含对手方/重大事项的条目(Item 1.01/2.01/5.02/8.01),剥掉内联 XBRL 噪声。
"""

from __future__ import annotations

import argparse
import json
import re
import time
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from typing import ClassVar

import httpx


def _contact_email() -> str:
    """抓取声明里的联系邮箱:环境变量优先,其次 git 配置;都没有则拒跑。

    SEC 公平访问政策要求声明可联系的 User-Agent,占位邮箱不合规。"""
    import os
    import subprocess

    email = os.environ.get("KM_EVAL_CONTACT_EMAIL", "").strip()
    if email:
        return email
    try:
        got = subprocess.run(
            ["/usr/bin/git", "config", "user.email"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except Exception:  # noqa: BLE001  # git 不可用时按未配置处理
        got = ""
    if got:
        return got
    raise SystemExit("未配置联系邮箱:请设置 KM_EVAL_CONTACT_EMAIL 或 git config user.email")


UA = {
    "User-Agent": (
        "kongming-eval-research/1.0 (local retrieval evaluation; low-rate single pass; "
        f"contact: {_contact_email()})"
    )
}
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUB_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
DOC_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn}/{doc}"

IX_HEADER = re.compile(r"<ix:header.*?</ix:header>", re.S | re.I)
WS = re.compile(r"[ \t\u00a0]+")
XBRL_TOKEN = re.compile(r"\b(?:us-gaap|dei|srt|cik|ecd|invest):[A-Za-z0-9_.]+")
ITEM = re.compile(r"Item\s+(\d+\.\d{2})", re.I)
KEEP_ITEMS = {"1.01", "2.01", "5.02", "8.01"}
# 请求间隔(秒):低频单次抓取,错误路径同样限速
GAP = 1.5


_client_instance: httpx.Client | None = None


def _client() -> httpx.Client:
    """进程内复用单个客户端(避免每次请求一次 TLS 握手)。"""
    global _client_instance
    if _client_instance is None:
        _client_instance = httpx.Client(timeout=60, headers=UA, follow_redirects=True)
    return _client_instance


def fetch(url: str) -> bytes:
    """带声明 User-Agent 取一份文件;429/5xx 指数退避重试,每次请求后限速。"""
    body = b""
    for attempt in range(3):
        try:
            resp = _client().get(url)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(GAP * (2**attempt))
                continue
            resp.raise_for_status()
            body = resp.content
            break
        finally:
            # 错误路径同样限速:失败后立刻连打会加剧对方压力
            time.sleep(GAP)
    return body


class _TextExtractor(HTMLParser):
    """HTML → 纯文本:跳过脚本/样式与隐藏块,块级标签换行。

    用 DOM 解析而非正则:正则会在属性值含 `>` 时截断、且处理不了嵌套隐藏块。
    """

    _BLOCK: ClassVar[frozenset[str]] = frozenset(
        {"p", "div", "tr", "table", "h1", "h2", "h3", "h4", "h5", "h6", "li", "br"}
    )
    _SKIP: ClassVar[frozenset[str]] = frozenset({"script", "style", "head"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        style = dict(attrs).get("style") or ""
        if "display:none" in style.replace(" ", "").lower() or dict(attrs).get("hidden"):
            self._skip_depth += 1
            self._hidden_stack = getattr(self, "_hidden_stack", [])
            self._hidden_stack.append(tag)
            return
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1
            return
        stack = getattr(self, "_hidden_stack", [])
        if stack and stack[-1] == tag:
            stack.pop()
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if not self._skip_depth and tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(raw: bytes) -> str:
    """HTML → 纯文本;先剥内联 XBRL 头,再走 DOM 解析,最后清 XBRL 记号噪声。"""
    text = raw.decode("utf-8", "replace")
    text = IX_HEADER.sub(" ", text)
    parser = _TextExtractor()
    parser.feed(text)
    body = "".join(parser.parts)
    body = XBRL_TOKEN.sub(" ", body)
    lines = [WS.sub(" ", line).strip() for line in body.splitlines()]
    return "\n".join(line for line in lines if line)


def pick_companies(limit: int) -> list[tuple[str, int]]:
    """按 SEC 官方 ticker→CIK 映射取前 limit 家(按 CIK 升序,与市值/行业无关)。"""
    data = json.loads(fetch(TICKERS_URL))
    rows = sorted(data.values(), key=lambda r: int(r["cik_str"]))
    return [(str(r["ticker"]), int(r["cik_str"])) for r in rows[:limit]]


def main() -> None:
    parser = argparse.ArgumentParser(description="采样 SEC 8-K 语料")
    parser.add_argument("--out", required=True)
    parser.add_argument("--companies", type=int, default=30)
    parser.add_argument("--per-company", type=int, default=8)
    args = parser.parse_args()

    out = Path(args.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    companies = pick_companies(args.companies)
    items_counter: Counter[str] = Counter()
    kept = 0
    for ticker, cik in companies:
        try:
            sub = json.loads(fetch(SUB_URL.format(cik=cik)))
        except Exception as e:  # noqa: BLE001  # 单家失败不中断整轮采样
            print(f"跳过 {ticker}: {e}")
            continue
        recent = sub["filings"]["recent"]
        rows = [
            r
            for r in zip(
                recent["form"],
                recent["accessionNumber"],
                recent["primaryDocument"],
                recent["filingDate"],
                strict=True,
            )
            if r[0] == "8-K"
        ][: args.per_company]
        for form, acc, doc, date in rows:
            accn = acc.replace("-", "")
            try:
                text = html_to_text(fetch(DOC_URL.format(cik=cik, accn=accn, doc=doc)))
            except Exception as e:  # noqa: BLE001  # 单份失败跳过
                print(f"跳过 {ticker} {date}: {e}")
                continue
            items = sorted({m.group(1) for m in ITEM.finditer(text)})
            if len(text) < 1500 or not (set(items) & KEEP_ITEMS):
                continue
            name = f"{ticker}_{date}_{accn[-6:]}.md"
            header = (
                f"# {ticker} {form} {date}\n\nregistrant: {ticker}\nform: {form}\n"
                f"filing_date: {date}\naccession: {acc}\nitems: {', '.join(items)}\n\n"
            )
            (out / name).write_text(header + text, encoding="utf-8")
            kept += 1
            items_counter.update(items)
    print(f"公司={len(companies)} 保留文档={kept}")
    print(f"Item 分布(前 10)={dict(items_counter.most_common(10))}")


if __name__ == "__main__":
    main()

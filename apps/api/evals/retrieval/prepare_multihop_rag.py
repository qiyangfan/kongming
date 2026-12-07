"""把 MultiHop-RAG 公开基准转成检索评测集形态(语料 Markdown + 文档名片段 gold)。

来源:HF `yixuantt/MultiHopRAG`(ODC-BY),609 篇新闻、2556 题,证据跨 2-4 篇
且涉及文档元数据(发布方/日期/类别)。产物写到仓库外——外部语料与题集不入库,
评测时用 `KM_EVAL_RETRIEVAL_DATASET` 指向产出的 yaml 绝对路径。

gold 片段取法:优先用 evidence 的 fact 原文;fact 非逐字时取它与父块的最长公共
子串(≥40 字符);片段必须唯一落入一个父块,否则该条证据作废、该题剔除。

用法:
  python evals/retrieval/prepare_multihop_rag.py --out /tmp/km-eval-external/multihop
  KM_EVAL_RETRIEVAL_DATASET=/tmp/km-eval-external/multihop/multihop_eval.yaml \
    pytest evals/retrieval -m retrieval
"""

from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, cast

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.retrieval_dataset import check_dataset  # noqa: E402
from kongming.rag.chunker import chunk_document  # noqa: E402

BASE = "https://huggingface.co/datasets/yixuantt/MultiHopRAG/resolve/main/"
SOURCES: tuple[tuple[str, str, str], ...] = (
    (
        "corpus.json",
        BASE + "corpus.json",
        "20b61b5ab84de84a927420c5d265b7ec8d859ae49980699958a787ade9e4d28f",
    ),
    (
        "MultiHopRAG.json",
        BASE + "MultiHopRAG.json",
        "03cfb4926461f868684903aadc8024447bdda5bb3f6804741424cce338515bff",
    ),
)
MIN_FRAGMENT = 40
_UNSAFE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff]+")


def download(out_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按固定地址取两份源文件并校验 sha256,返回 (语料, 问题集)。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    loaded: dict[str, Any] = {}
    with httpx.Client(timeout=600, follow_redirects=True) as client:
        for name, url, digest in SOURCES:
            target = out_dir / name
            if not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                resp = client.get(url)
                resp.raise_for_status()
                target.write_bytes(resp.content)
            got = hashlib.sha256(target.read_bytes()).hexdigest()
            if got != digest:
                raise SystemExit(f"{name}: sha256 不符(期望 {digest},实际 {got}),源文件已变更")
            loaded[name] = json.loads(target.read_text(encoding="utf-8"))
    return loaded["corpus.json"], loaded["MultiHopRAG.json"]


def doc_file_name(title: str, body: str) -> str:
    """文档名 = 可读标题 + 内容指纹;标题含路径不安全字符且可能超长。"""
    safe = _UNSAFE.sub("_", title).strip("_")[:60] or "doc"
    digest = hashlib.sha256(f"{title}\n{body}".encode()).hexdigest()[:8]
    return f"{safe}__{digest}.md"


def to_markdown(entry: dict[str, Any]) -> str:
    """语料条目 → Markdown;元数据单独成行,问句涉及元数据时能命中。"""
    meta = (
        f"source: {entry['source']}\npublished_at: {entry['published_at']}\n"
        f"category: {entry['category']}\nauthor: {entry['author']}\nurl: {entry['url']}"
    )
    return f"# {entry['title']}\n\n{meta}\n\n{entry['body']}"


def write_corpus(
    corpus: list[dict[str, Any]], corpus_dir: Path
) -> tuple[dict[str, str], dict[str, str]]:
    """写语料 Markdown;返回 (文档名→正文, 原标题→文档名)。

    先清掉目录里的旧产物:文档名带内容指纹,指纹算法或源文件一变就会换名,
    不清目录会把历史版本留在语料里变成重复文档。
    """
    corpus_dir.mkdir(parents=True, exist_ok=True)
    # 只清本脚本自己的产物(文件名带 8 位内容指纹),不碰目录里的其他文件
    for stale in corpus_dir.glob("*__????????.md"):
        stale.unlink()
    texts: dict[str, str] = {}
    by_title: dict[str, str] = {}
    for entry in corpus:
        name = doc_file_name(str(entry["title"]), str(entry["body"]))
        texts[name] = to_markdown(entry)
        by_title[str(entry["title"])] = name
    for name, text in texts.items():
        (corpus_dir / name).write_text(text, encoding="utf-8")
    return texts, by_title


def parents_of(name: str, texts: dict[str, str], cache: dict[str, list[str]]) -> list[str]:
    """父块正文列表(带缓存);与评测器同一分块纯函数。"""
    if name not in cache:
        chunks = chunk_document(name, texts[name])
        cache[name] = [str(c["content"]) for c in chunks if c["level"] == "PARENT"]
    return cache[name]


def pick_fragment(fact: str, parents: list[str]) -> str | None:
    """返回唯一落入某个父块的片段;整句命中优先,否则取最长公共子串。"""
    hits = [p for p in parents if fact in p]
    # 整句命中也要守最短长度:极短片段在语料重切后极易变成多命中
    if len(hits) == 1 and len(fact) >= MIN_FRAGMENT:
        return fact
    candidates: list[tuple[int, str]] = []
    for parent in parents:
        match = difflib.SequenceMatcher(None, fact, parent, autojunk=False).find_longest_match(
            0, len(fact), 0, len(parent)
        )
        if match.size >= MIN_FRAGMENT:
            candidates.append((match.size, parent[match.b : match.b + match.size]))
    for _, fragment in sorted(candidates, key=lambda item: -item[0]):
        if sum(1 for p in parents if fragment in p) == 1:
            return fragment
    return None


def parse_evidence(raw: object) -> list[dict[str, Any]]:
    """evidence_list 是 Python 字面量字符串,按字面量解析。"""
    parsed = ast.literal_eval(raw) if isinstance(raw, str) else raw
    if not isinstance(parsed, list):
        return []
    items = cast("list[object]", parsed)
    return [cast("dict[str, Any]", item) for item in items if isinstance(item, dict)]


def category_of(keys: set[tuple[str, int]]) -> str:
    """按 gold 父块分布定跳型:单父块=单跳,同文档多父块=同文档多跳,余为跨文档。"""
    if len(keys) <= 1:
        return "single_hop"
    if len({doc for doc, _ in keys}) == 1:
        return "multi_hop_doc"
    return "multi_hop_cross"


def build_question(
    query: dict[str, Any],
    by_title: dict[str, str],
    texts: dict[str, str],
    cache: dict[str, list[str]],
    ambiguous_titles: set[str] | None = None,
) -> dict[str, Any] | None:
    """单题 gold 构建:证据逐条映射为唯一片段,任一条失败即整题剔除。"""
    gold: dict[str, list[str]] = {}
    keys: set[tuple[str, int]] = set()
    for item in parse_evidence(query.get("evidence_list")):
        title = str(item.get("title") or "")
        if ambiguous_titles and title in ambiguous_titles:
            return None
        name = by_title.get(title)
        fact = str(item.get("fact") or "")
        if name is None or not fact:
            return None
        parents = parents_of(name, texts, cache)
        fragment = pick_fragment(fact, parents)
        if fragment is None:
            return None
        index = next(i for i, parent in enumerate(parents) if fragment in parent)
        keys.add((name, index))
        snippets = gold.setdefault(name, [])
        if fragment not in snippets:
            snippets.append(fragment)
    qid = f"mhr_{hashlib.sha256(str(query['query']).encode()).hexdigest()[:10]}"
    return {
        "id": qid,
        "question": str(query["query"]),
        "category": category_of(keys),
        "gold": [{"doc": doc, "snippets": snips} for doc, snips in sorted(gold.items())],
    }


def build(
    corpus: list[dict[str, Any]],
    queries: list[dict[str, Any]],
    corpus_dir: Path,
) -> tuple[dict[str, str], list[dict[str, Any]], Counter[str]]:
    """写语料并生成问题集;返回 (文档名→正文, 可用问题, 剔除原因计数)。"""
    texts, by_title = write_corpus(corpus, corpus_dir)
    # 重名标题:引用无法唯一定位文档,涉及该标题的题整题剔除
    title_counts: Counter[str] = Counter(str(entry["title"]) for entry in corpus)
    ambiguous_titles = {t for t, n in title_counts.items() if n > 1}
    seen_ids: set[str] = set()
    cache: dict[str, list[str]] = {}
    dropped: Counter[str] = Counter()
    usable: list[dict[str, Any]] = []
    for query in queries:
        if not parse_evidence(query.get("evidence_list")):
            dropped["无证据(null 题)"] += 1
            continue
        record = build_question(query, by_title, texts, cache, ambiguous_titles)
        if record is None:
            dropped["证据片段无法唯一映射"] += 1
            continue
        if record["id"] in seen_ids:
            dropped["重复题号"] += 1
            continue
        seen_ids.add(str(record["id"]))
        usable.append(record)
    return texts, usable, dropped


def pick_sample(usable: list[dict[str, Any]], limit: int, seed: int) -> list[dict[str, Any]]:
    """按 sha256(seed+题号) 排序取前 limit 题;不依赖 random,跨版本结果稳定。"""
    if not limit or limit >= len(usable):
        return list(usable)
    ranked = sorted(usable, key=lambda q: hashlib.sha256(f"{seed}{q['id']}".encode()).hexdigest())
    return ranked[:limit]


def main() -> None:
    parser = argparse.ArgumentParser(description="MultiHop-RAG → 检索评测集")
    parser.add_argument("--out", required=True, help="产物目录(仓库外)")
    parser.add_argument("--limit", type=int, default=300, help="抽样题数;0 表示全量")
    parser.add_argument("--seed", type=int, default=20261204)
    parser.add_argument("--tenant", default="default")
    parser.add_argument("--datasource-key", default="multihop")
    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument(
        "--min-macro-recall",
        type=float,
        default=None,
        help="坏档闸下限;缺省不写(评测按 0.5),首轮基线后可按实测声明",
    )
    args = parser.parse_args()

    out_dir = Path(args.out).expanduser().resolve()
    corpus, queries = download(out_dir / "source")
    corpus_dir = out_dir / "corpus"
    texts, usable, dropped = build(corpus, queries, corpus_dir)

    picked = pick_sample(usable, args.limit, args.seed)
    picked.sort(key=lambda q: str(q["id"]))

    categories = sorted({str(q["category"]) for q in picked})
    multihop = sum(1 for q in picked if str(q["category"]).startswith("multi_hop"))
    dataset: dict[str, Any] = {
        "tenant": args.tenant,
        "datasource_key": args.datasource_key,
        "corpus_dir": str(corpus_dir),
        "top_k": args.top_k,
        "min_questions": max(1, int(len(picked) * 0.9)),
        "min_multihop": max(1, int(multihop * 0.9)),
        "expect_categories": categories,
    }
    if args.min_macro_recall is not None:
        dataset["min_macro_recall"] = args.min_macro_recall
    payload = {"dataset": dataset, "questions": picked}
    check_dataset(dataset, picked)

    yml = out_dir / "multihop_eval.yaml"
    yml.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False, width=10**6),
        encoding="utf-8",
    )

    parents_total = children_total = 0
    for name, text in texts.items():
        chunks = chunk_document(name, text)
        parents_total += sum(1 for c in chunks if c["level"] == "PARENT")
        children_total += sum(1 for c in chunks if c["level"] == "CHILD")

    print(f"语料文档={len(texts)} 父块={parents_total} 子块={children_total}")
    on_disk = len(list(corpus_dir.glob("*.md")))
    print(f"语料目录文件数={on_disk}(与文档数一致={on_disk == len(texts)})")
    print(f"问题:总={len(queries)} 可用={len(usable)} 抽样={len(picked)}")
    print(f"剔除原因={dict(dropped)}")
    print(f"跳型分布={dict(Counter(str(q['category']) for q in picked))}")
    print(f"题集={yml}")
    print(f"语料目录={corpus_dir}")
    print(f"数据源={args.datasource_key}(需先在评测租户登记专用数据源)")


if __name__ == "__main__":
    main()

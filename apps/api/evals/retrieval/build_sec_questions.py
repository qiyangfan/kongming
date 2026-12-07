"""从已建索引的 SEC 8-K 语料生成跨文档桥接题集(gold 片段程序校验,题面不点名桥接实体)。

实体取自我们自己的实体索引(锚点角色),因此题目考察的桥接键正是图路径能用的键;
题面只给"种子申报"(公司 + 日期),桥接实体必须由种子文档推导出来,词面匹配答不了。

四类题:
- multi_hop_cross(跨公司):种子申报 + 其他申报人的申报共享同一实体
- multi_hop_cross(同主体跨文件):同一家公司两份申报共享同一实体
- multi_hop_doc:一份申报内两处证据(不同实体)落在不同父块
- single_hop:单份申报内可答的对照题

用法(需先完成该数据源的实体抽取):
  python evals/retrieval/build_sec_questions.py --corpus DIR --out DIR --datasource-key sec8k
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, cast

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.retrieval_dataset import check_dataset  # noqa: E402
from kongming.rag.chunker import chunk_document  # noqa: E402
from kongming.rag.entity_roles import is_bridgeable_anchor  # noqa: E402

ANCHOR_ROLES = ("OPERATOR", "REGISTRATION", "MODEL", "PRODUCT", "CONTRACT_ID", "ORG")
MIN_SNIPPET = 40
MAX_DF_RATIO = 0.25
# 监管与市场基础设施样板词:出现在大量申报里,当作桥接键只会把无关申报连起来
BOILERPLATE = re.compile(
    r"securities and exchange commission|\bsec\b|nasdaq|nyse|new york stock exchange|"
    r"depositary trust|cede & co|internal revenue|transfer agent|registrar|"
    r"independent registered public accounting|financial accounting standards board|"
    r"delaware|new york|washington|united states|form 8-k|item \d|rule \d|section \d",
    re.I,
)
# 抽取器会把「Exhibit 10.1」「Credit Agreement」这类法务样板标成锚点角色,
# 用它们桥接只会把无关申报连起来;桥接键必须是机构名或可辨识的编号/证券标识
GENERIC_HEAD = re.compile(
    r"^(?:exhibit|exhibits|item|rule|section|form|schedule|appendix|part|article|"
    r"agreement|plan|program|arrangement|letter|amendment|restatement|certificate|"
    r"indenture|note|notes|facility|facilities|offering|registration|statement|"
    r"prospectus|supplement|report|notice|press release|annual|quarterly)\b",
    re.I,
)
EXHIBIT_REF = re.compile(r"\bexhibits?\s+\d", re.I)
CORP_SUFFIX = re.compile(
    r"(?:Inc\.|LLC|L\.L\.C\.|Ltd\.|Limited|Corp\.|Corporation|Company|N\.A\.|N\.V\.|"
    r"plc|PLC|GmbH|L\.P\.|LLP|Bank|Bancorp|Holdings|Partners|Capital|Securities|"
    r"Insurance|Pharmaceuticals|Therapeutics|Technologies|Systems|Energy|Resources|"
    r"Industries|Trust|Group|Foundation|University|Institute)\s*$",
    re.I,
)
DATE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|"
    r"november|december)\s+\d{1,2},?\s+\d{4}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b|"
    r"\b\d{4}-\d{2}-\d{2}\b",
    re.I,
)
CITATION = re.compile(
    r"\bcfr\b|^\s*(rule|section|item|form|exhibit|schedule|appendix|part|article)\b|"
    r"\bexchange act\b|\bsecurities act\b|\bregulation\s+[a-z-]+\b",
    re.I,
)
NUMERIC_ONLY = re.compile(r"^[\d\s.,$%()\-]+$")
SECURITY_ID = re.compile(
    r"\d+(\.\d+)?\s*%|\bnotes?\b.*\bdue\b|\bseries\s+[a-z0-9]+\b",
    re.I,
)
# 证据句不能是附件索引/引用样板
SENT_NOISE = re.compile(
    r"filed as exhibits?|incorporated herein by reference|exhibits? \d+\.\d+|"
    r"furnished herewith|attached hereto",
    re.I,
)
REGISTRANT_MARK = re.compile(r"\(Exact name of registrant as specified in its charter\)", re.I)
CAPS_LINE = re.compile(r"^([A-Z][A-Z0-9&.,'’\- ]{3,80})$", re.M)
_SUFFIX_WORDS = re.compile(
    r"\b(inc|corp|corporation|company|co|llc|l\.l\.c|ltd|limited|plc|gmbh|lp|l\.p|llp|"
    r"n\.a|n\.v|holdings|group|trust|the)\b"
)
SENT_SPLIT = re.compile(r"(?<=[.;:])\s+|\n+")


def core_name(name: str) -> str:
    """机构名归一:小写、去标点、去公司形式后缀,用于判断"是不是同一家"。"""
    text = re.sub(r"[^a-z0-9 ]+", " ", name.lower())
    text = _SUFFIX_WORDS.sub(" ", text)
    return " ".join(text.split())


CAPS_BLACKLIST = re.compile(
    r"\b(act|exchange|securities|commission|form|item|section|rule|pursuant|washington|"
    r"united states|registration|statement|report|notice|of the)\b",
    re.I,
)


def registrant_names(text: str, ticker: str) -> set[str]:
    """申报人自身名字集合:ticker + 章程括号前最近的「像公司名」的全大写行。

    括号前的全大写行不一定是公司名(实测出现过 "OF THE SECURITIES EXCHANGE ACT OF
    1934" 这类小标题),带法规/表单词的行一律跳过。
    """
    names: set[str] = {ticker} if ticker else set()
    mark = REGISTRANT_MARK.search(text)
    if mark:
        caps = cast("list[str]", CAPS_LINE.findall(text[: mark.start()]))
        for line in reversed(caps):
            candidate = line.strip()
            if CAPS_BLACKLIST.search(candidate):
                continue
            names.add(candidate)
            break
    return {name for name in names if name}


def doc_meta(text: str) -> tuple[str, str, str]:
    """取 (公司键, 申报日期, 展示名)。

    公司键用 ticker 去序列后缀:同一申报人的各份申报版式不一,全名提取时有时无,
    用全名分组会把同一家拆成两家(实测出现过同一公司两份申报被判成跨公司)。
    """
    ticker = re.search(r"^registrant:\s*(.+)$", text, re.M)
    date = re.search(r"^filing_date:\s*(.+)$", text, re.M)
    raw = ticker.group(1).strip() if ticker else ""
    key = raw
    names = registrant_names(text, raw)
    full = max(names, key=len) if names else ""
    display = full if len(full) > len(key) else key
    return key, (date.group(1).strip() if date else ""), display


def sentences(text: str) -> list[str]:
    """正文按句切分(跳过头部元数据块)。"""
    body = text.split("\n\n", 1)[1] if "\n\n" in text else text
    return [s.strip() for s in SENT_SPLIT.split(body) if len(s.strip()) >= MIN_SNIPPET]


def parents_of(doc_name: str, text: str) -> list[str]:
    """父块正文列表(与评测器同一分块纯函数)。"""
    return [str(c["content"]) for c in chunk_document(doc_name, text) if c["level"] == "PARENT"]


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


async def load_entity_docs(datasource_key: str, tenant_key: str) -> dict[str, set[str]]:
    """从实体索引读 锚点实体 → 出现文档名(按原文名聚合)。"""
    from sqlalchemy import text as sql_text

    from kongming.db import get_sessionmaker

    async with get_sessionmaker()() as session:
        tenant_id = str(
            (
                await session.execute(
                    sql_text("SELECT id FROM public.sys_tenant WHERE tenant_key=:k"),
                    {"k": tenant_key},
                )
            ).scalar_one()
        )
        rows = (
            await session.execute(
                sql_text(
                    "SELECT min(e.name) AS name, e.name_normalized AS norm,"
                    "  d.doc_name AS doc_name"
                    " FROM rag.document_chunk_entities e"
                    " JOIN rag.document_chunks c ON c.id = e.chunk_id"
                    " JOIN rag.documents d ON d.id = e.document_id"
                    " WHERE e.tenant_id = :tid AND e.datasource_key = :ds"
                    "   AND e.role = ANY(:roles)"
                    " GROUP BY e.name_normalized, d.doc_name"
                    " ORDER BY e.name_normalized ASC, d.doc_name ASC"
                ),
                {"tid": tenant_id, "ds": datasource_key, "roles": list(ANCHOR_ROLES)},
            )
        ).mappings()
        mapping: dict[str, set[str]] = defaultdict(set)
        for row in rows:
            mapping[str(row["norm"])].add(str(row["doc_name"]))
    return mapping


def sentence_with_entity(text: str, entity: str) -> str | None:
    """取包含该实体原文名的句子(先精确后忽略大小写);附件索引句不算证据。"""
    for sent in sentences(text):
        if entity in sent or entity.lower() in sent.lower():
            return sent
    return None


def _entity_pattern(entity: str) -> re.Pattern[str]:
    """实体的宽松匹配:忽略大小写与词间标点差异(索引名与正文写法常不同)。"""
    tokens = [re.escape(tok) for tok in re.split(r"[\s,.;:&'\-]+", entity) if tok]
    if not tokens:
        return re.compile(re.escape(entity), re.I)
    return re.compile(r"[\s,.;:&'\-]*".join(tokens), re.I)


def masked_quote(sentence: str, entity: str, span: int = 70) -> str | None:
    """种子句里以桥接实体为中心的片段,实体本身挖空;句中找不到实体返回 None。

    题面靠这段引文把种子段落词面锚定住,桥接实体仍需从种子段落读出来才能找目标
    文档。挖不到实体说明该句不是可靠证据,弃题而不是把实体原样留在题面。
    """
    match = _entity_pattern(entity).search(sentence)
    if match is None:
        return None
    start = max(0, match.start() - span)
    end = min(len(sentence), match.end() + span)
    fragment = sentence[start:end]
    return _entity_pattern(entity).sub("____", fragment).strip()


def usable_gold(
    doc_names: list[str], snippets: dict[str, str], docs: dict[str, str]
) -> list[dict[str, Any]] | None:
    """每份文档片段唯一落入一个父块,且各文档片段不得重复(关联申报人常交重复申报)。"""
    gold: list[dict[str, Any]] = []
    seen: set[str] = set()
    for doc in doc_names:
        snippet = snippets[doc]
        if sum(1 for p in parents_of(doc, docs[doc]) if snippet in p) != 1:
            return None
        key = _norm(snippet)
        if key in seen:
            return None
        seen.add(key)
        gold.append({"doc": doc, "snippets": [snippet]})
    return gold


def build_cross(
    docs: dict[str, str],
    meta: dict[str, tuple[str, str, str]],
    entity_docs: dict[str, set[str]],
    snippets: dict[tuple[str, str], str],
    *,
    limit: int,
    seeds_per_entity: int,
    max_targets: int,
) -> list[dict[str, Any]]:
    """跨公司桥接:同一实体出现在不同申报人的申报里。"""
    out: list[dict[str, Any]] = []
    used: set[tuple[str, str]] = set()
    for entity, doc_set in sorted(entity_docs.items(), key=lambda kv: -len(kv[1])):
        present = [d for d in sorted(doc_set) if (d, entity) in snippets]
        if len({meta[d][0] for d in present}) < 2:
            continue
        made = 0
        for seed in present:
            if made >= seeds_per_entity:
                break
            seed_company, seed_date, seed_display = meta[seed]
            if (seed, entity) in used:
                continue
            targets = [d for d in present if meta[d][0] != seed_company][:max_targets]
            picked = [seed, *targets]
            gold = usable_gold(picked, {d: snippets[(d, entity)] for d in picked}, docs)
            quote = masked_quote(snippets[(seed, entity)], entity)
            if gold is None or quote is None:
                continue
            used.add((seed, entity))
            made += 1
            out.append(
                {
                    "id": f"sec_x_{len(out):04d}",
                    "question": (
                        f"In {seed_display}'s 8-K filed on {seed_date}, the filing states: "
                        f'"{quote}". Which other '
                        f"companies' 8-K filings name that same counterparty or service provider?"
                    ),
                    "category": "multi_hop_cross",
                    "bridge_entity": entity,
                    "gold": gold,
                }
            )
        if len(out) >= limit:
            break
    return out


def build_same_company(
    docs: dict[str, str],
    meta: dict[str, tuple[str, str, str]],
    entity_docs: dict[str, set[str]],
    snippets: dict[tuple[str, str], str],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """同主体跨文件:同一家公司两份申报共享同一实体(排除几乎每份都出现的自指实体)。"""
    docs_per_company: Counter[str] = Counter(meta[d][0] for d in docs)
    out: list[dict[str, Any]] = []
    for entity, doc_set in sorted(entity_docs.items(), key=lambda kv: -len(kv[1])):
        by_company: dict[str, list[str]] = defaultdict(list)
        for doc in sorted(doc_set):
            if (doc, entity) in snippets:
                by_company[meta[doc][0]].append(doc)
        for company, group in by_company.items():
            if len(group) < 2 or len(group) > 0.5 * docs_per_company[company]:
                continue
            pair = group[:2]
            gold = usable_gold(pair, {d: snippets[(d, entity)] for d in pair}, docs)
            quote = masked_quote(snippets[(pair[0], entity)], entity)
            if gold is None or quote is None:
                continue
            out.append(
                {
                    "id": f"sec_c_{len(out):04d}",
                    "question": (
                        f"In {meta[pair[0]][2]}'s 8-K filed on {meta[pair[0]][1]}, the filing "
                        f'states: "{quote}". Which '
                        f"other 8-K filed by {meta[pair[0]][2]} names that same counterparty or "
                        f"service provider?"
                    ),
                    "bridge_entity": entity,
                    "category": "multi_hop_cross",
                    "gold": gold,
                }
            )
            break
        if len(out) >= limit:
            break
    return out


def build_in_doc(
    docs: dict[str, str],
    meta: dict[str, tuple[str, str, str]],
    snippets: dict[tuple[str, str], str],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """同文档多跳:一份申报内两处证据(不同实体)落在不同父块。"""
    per_doc: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for (doc, entity), sent in snippets.items():
        per_doc[doc].append((entity, sent))
    out: list[dict[str, Any]] = []
    for doc, pairs in sorted(per_doc.items()):
        parents = parents_of(doc, docs[doc])
        picked: list[str] = []
        picked_entities: list[str] = []
        seen_parents: set[int] = set()
        seen_entities: set[str] = set()
        for entity, sent in pairs:
            if entity in seen_entities:
                continue
            hits = [i for i, p in enumerate(parents) if sent in p]
            if len(hits) != 1 or hits[0] in seen_parents:
                continue
            index = hits[0]
            seen_parents.add(index)
            seen_entities.add(entity)
            picked.append(sent)
            picked_entities.append(entity)
            if len(picked) == 2:
                break
        if len(picked) < 2:
            continue
        quotes = [
            masked_quote(picked[0], picked_entities[0]),
            masked_quote(picked[1], picked_entities[1]),
        ]
        if any(q is None for q in quotes):
            continue
        _, date, display = meta[doc]
        out.append(
            {
                "id": f"sec_d_{len(out):04d}",
                "question": (
                    f"In {display}'s 8-K filed on {date}, the filing states: "
                    f'"{quotes[0]}" and '
                    f'"{quotes[1]}". Which counterparties '
                    f"or service providers are named in those passages?"
                ),
                "category": "multi_hop_doc",
                "bridge_entities": picked_entities,
                "gold": [{"doc": doc, "snippets": picked}],
            }
        )
        if len(out) >= limit:
            break
    return out


def build_single(
    docs: dict[str, str],
    meta: dict[str, tuple[str, str, str]],
    snippets: dict[tuple[str, str], str],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """单跳对照:单份申报内一处证据可答。"""
    out: list[dict[str, Any]] = []
    seen_docs: set[str] = set()
    for (doc, entity), sent in sorted(snippets.items()):
        if doc in seen_docs:
            continue
        gold = usable_gold([doc], {doc: sent}, docs)
        quote = masked_quote(sent, entity)
        if gold is None or quote is None:
            continue
        seen_docs.add(doc)
        _, date, display = meta[doc]
        out.append(
            {
                "id": f"sec_s_{len(out):04d}",
                "question": (
                    f"In {display}'s 8-K filed on {date}, the filing states: "
                    f'"{quote}". Which counterparty or service provider '
                    f"is named in that passage?"
                ),
                "category": "single_hop",
                "bridge_entity": entity,
                "gold": gold,
            }
        )
        if len(out) >= limit:
            break
    return out


def shuffle_stable(items: list[dict[str, Any]], seed: int) -> list[dict[str, Any]]:
    """按 sha256(seed+题号) 排序;不依赖 random,跨版本结果稳定。"""
    return sorted(items, key=lambda q: hashlib.sha256(f"{seed}{q['id']}".encode()).hexdigest())


def _write_dataset(
    out_dir: Path,
    args: argparse.Namespace,
    corpus_dir: Path,
    picked: list[dict[str, Any]],
) -> Path:
    """组装题集声明、写盘前自检并落 yaml;返回题集路径。"""
    multihop = sum(1 for q in picked if str(q["category"]).startswith("multi_hop"))
    dataset: dict[str, Any] = {
        "tenant": args.tenant,
        "datasource_key": args.datasource_key,
        "corpus_dir": str(corpus_dir),
        "top_k": args.top_k,
        "min_questions": max(1, int(len(picked) * 0.9)),
        "min_multihop": max(1, int(multihop * 0.9)),
        "expect_categories": sorted({str(q["category"]) for q in picked}),
    }
    if args.min_macro_recall is not None:
        dataset["min_macro_recall"] = args.min_macro_recall
    check_dataset(dataset, picked)
    yml = out_dir / "sec8k_eval.yaml"
    yml.write_text(
        yaml.safe_dump(
            {"dataset": dataset, "questions": picked},
            allow_unicode=True,
            sort_keys=False,
            width=10**6,
        ),
        encoding="utf-8",
    )
    return yml


def main() -> None:
    parser = argparse.ArgumentParser(description="SEC 8-K 索引 → 跨文档桥接题集")
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--datasource-key", default="sec8k")
    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument("--seed", type=int, default=20261205)
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--seeds-per-entity", type=int, default=5)
    parser.add_argument("--min-macro-recall", type=float, default=None)
    parser.add_argument("--tenant", default="default")
    parser.add_argument("--max-targets", type=int, default=4)
    args = parser.parse_args()

    corpus_dir = Path(args.corpus).expanduser().resolve()
    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    docs = {p.name: p.read_text(encoding="utf-8") for p in sorted(corpus_dir.glob("*.md"))}
    meta = {name: doc_meta(text) for name, text in docs.items()}

    raw = asyncio.run(load_entity_docs(args.datasource_key, args.tenant))
    cap = max(2, int(len(docs) * MAX_DF_RATIO))
    # 申报人自身名字不是桥接键:同一实体在自家申报里反复出现不代表跨文档关联
    self_cores: dict[str, set[str]] = {}
    for name, text in docs.items():
        ticker = re.search(r"^registrant:\s*(.+)$", text, re.M)
        raw_ticker = ticker.group(1).strip() if ticker else ""
        self_cores[name] = {
            core for core in (core_name(n) for n in registrant_names(text, raw_ticker)) if core
        }

    def is_self(doc: str, entity: str) -> bool:
        entity_core = core_name(entity)
        return any(
            entity_core and (entity_core in self_core or self_core in entity_core)
            for self_core in self_cores[doc]
        )

    entity_docs: dict[str, set[str]] = {}
    for entity, doc_set in raw.items():
        if (
            not (2 <= len(doc_set) <= cap)
            or BOILERPLATE.search(entity)
            or not is_bridgeable_anchor(entity)
        ):
            continue
        kept = {d for d in doc_set if d in docs and not is_self(d, entity)}
        if len(kept) >= 2:
            entity_docs[entity] = kept
    snippets: dict[tuple[str, str], str] = {}
    for entity, doc_set in entity_docs.items():
        for doc in doc_set:
            sent = sentence_with_entity(docs[doc], entity)
            if sent:
                snippets[(doc, entity)] = sent

    cross = build_cross(
        docs,
        meta,
        entity_docs,
        snippets,
        limit=args.limit,
        seeds_per_entity=args.seeds_per_entity,
        max_targets=args.max_targets,
    )
    same_company = build_same_company(docs, meta, entity_docs, snippets, limit=args.limit // 3)
    in_doc = build_in_doc(docs, meta, snippets, limit=args.limit // 4)
    single = build_single(docs, meta, snippets, limit=args.limit // 4)
    picked = shuffle_stable(cross + same_company + in_doc + single, args.seed)

    yml = _write_dataset(out_dir, args, corpus_dir, picked)
    print(
        f"语料文档={len(docs)} 索引锚点实体={len(raw)} 入选={len(entity_docs)} "
        f"可用片段={len(snippets)}"
    )
    print(
        f"题目:跨公司={len(cross)} 同主体跨文件={len(same_company)} "
        f"同文档多跳={len(in_doc)} 单跳={len(single)}"
    )
    print(f"跳型分布={dict(Counter(str(q['category']) for q in picked))}")
    print(f"题集={yml}")


if __name__ == "__main__":
    main()

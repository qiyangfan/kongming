"""检索质量评测(retrieval 层):语料幂等上传→逐题文档检索试跑→Recall@k/全跳覆盖。

gold=文档名+必含片段(运行时经 chunk_document 映射父块,不硬编码块 id);
指标纯函数见 evals/retrieval_metrics.py(默认门禁单测守护)。运行:
pytest evals/retrieval -m retrieval(评估环境显式触发;缺凭证由父 conftest 整层跳过)。
基线口径:RETRIEVAL_EVAL 行进 README 基线表,红线=macro Recall@5 劣化 ≥5pp。
`KM_EVAL_RETRIEVAL_DATASET` 可指定题集文件(真实语料按同形态指向自有 dataset);
逐题输出附 `paths=` 逐路父块级 Recall@k,用于归因哪一路贡献/丢失。
题集可用 expect_categories / min_questions / min_multihop / min_macro_recall 声明
期望(缺省三类跳型与 0.5 坏档闸),外部基准按其实际覆盖的跳型声明。
"""
# pyright: reportPrivateUsage=false

import os
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import yaml
from conftest import API_BASE, _login

from evals.retrieval_dataset import (
    DatasetInvalid,
    check_dataset,
    min_macro_recall,
)
from evals.retrieval_dataset import (
    top_k as _declared_top_k,
)
from evals.retrieval_metrics import (
    full_hop_coverage,
    gold_parent_keys,
    macro,
    recall_at_k,
)
from kongming.rag.chunker import chunk_document

pytestmark = [pytest.mark.retrieval]

RETR_DIR = Path(__file__).parent
# 抽取作业未清空时图路径停用(部分索引不做跨文档桥接):此时的召回与基线不可比,
# 显式失败而非记一个降质数字;no_anchor(该数据源无锚点角色实体)属稳定形态,
# entity_disabled 属消融形态,两者照常记录
_INDEX_NOT_READY_STATE = "off:jobs_pending"


def _load_dataset() -> dict[str, Any]:
    name = os.environ.get("KM_EVAL_RETRIEVAL_DATASET", "retrieval_eval.yaml")
    yml = RETR_DIR / name
    loaded = cast("object", yaml.safe_load(yml.read_text(encoding="utf-8")))
    if not isinstance(loaded, dict):
        raise pytest.UsageError(f"{yml.name}: 顶层必须是映射(dataset/questions)")
    return cast("dict[str, Any]", loaded)


def _check_dataset(cfg: dict[str, Any], questions: list[dict[str, Any]]) -> None:
    """评测集自检:题量/多跳下限 + 跳型覆盖(retrieval-eval spec);不满足即拒启动。"""
    try:
        check_dataset(cfg, questions)
    except DatasetInvalid as e:
        raise pytest.UsageError(str(e)) from e


def _map_gold(
    questions: list[dict[str, Any]], texts: dict[str, str]
) -> dict[str, set[tuple[str, int]]]:
    """gold 预映射:语料本地分块(与服务端同一纯函数),片段非法即拒绝启动。"""
    gold_by_id: dict[str, set[tuple[str, int]]] = {}
    for q in questions:
        gold: set[tuple[str, int]] = set()
        for g in cast("list[dict[str, Any]]", q["gold"]):
            doc_name = str(g["doc"])
            if doc_name not in texts:
                raise pytest.UsageError(f"{q['id']}: gold 文档不在语料: {doc_name}")
            snippets = [str(s) for s in cast("list[Any]", g["snippets"])]
            try:
                gold |= gold_parent_keys(
                    chunk_document(doc_name, texts[doc_name]), doc_name, snippets
                )
            except ValueError as e:
                raise pytest.UsageError(f"{q['id']}: {e}") from e
        gold_by_id[str(q["id"])] = gold
    return gold_by_id


async def _upload_corpus(
    c: httpx.AsyncClient, texts: dict[str, str], headers: dict[str, str], dsk: str
) -> list[str]:
    """语料幂等上传(同内容 skipped;内容变更重切,块数随更新),返回 doc_id 列表。"""
    doc_ids: list[str] = []
    for name, content in texts.items():
        r = await c.post(
            "/system/document/upload",
            headers=headers,
            files={"file": (name, content.encode("utf-8"), "text/markdown")},
            data={"datasource_key": dsk},
        )
        assert r.status_code == 200, f"{name}: 语料上传失败 {r.status_code} {r.text[:200]}"
        doc_ids.append(str(r.json()["doc_id"]))
    return doc_ids


async def _parent_keys(
    c: httpx.AsyncClient, headers: dict[str, str], dsk: str
) -> dict[str, tuple[str, int]]:
    """父块 id → (文档名, 序号);逐路命中按父块级口径对齐 gold。"""
    docs = cast(
        "list[dict[str, Any]]",
        (
            await c.get(
                "/system/document/documents", headers=headers, params={"datasource_key": dsk}
            )
        ).json(),
    )
    key_map: dict[str, tuple[str, int]] = {}
    for doc in docs:
        rows = cast(
            "list[dict[str, Any]]",
            (await c.get(f"/system/document/documents/{doc['id']}/chunks", headers=headers)).json(),
        )
        for row in rows:
            if str(row.get("chunk_level")) == "PARENT":
                key_map[str(row["id"])] = (str(doc["doc_name"]), int(row["seq"]))
    return key_map


async def _probe_question(
    c: httpx.AsyncClient,
    q: dict[str, Any],
    headers: dict[str, str],
    dsk: str,
    top_k: int,
    gold_by_id: dict[str, set[tuple[str, int]]],
    parent_keys: dict[str, tuple[str, int]],
) -> tuple[str, str, float, bool, list[str], str | None, dict[str, float], str]:
    """单题检索试跑评分;环境异常/非 200 记入该行错误列,不抛出。

    末位为逐路父块级 Recall@k(路名→值;实体路未启用时无该键)。"""
    qid = str(q["id"])
    try:
        r = await c.get(
            "/system/document/retrieval-probe",
            headers=headers,
            params={
                "datasource_key": dsk,
                "question": str(q["question"]),
                "parent_top_k": top_k,
            },
        )
        if r.status_code != 200:
            return (qid, str(q["category"]), 0.0, False, [], f"HTTP {r.status_code}", {}, "")
        body = cast("dict[str, Any]", r.json())
        graph = cast("dict[str, Any]", body.get("entity_graph") or {})
        graph_state = f"{'on' if graph.get('active') else 'off'}:{graph.get('reason', '')}"
        ranked = [(str(p["doc_name"]), int(p["seq"])) for p in body["parents"]]
        gold = gold_by_id[qid]
        rec = recall_at_k(gold, ranked, top_k)
        fh = full_hop_coverage(gold, ranked, top_k)
        missing = sorted(f"{d}#{s}" for d, s in gold.difference(ranked[:top_k]))
        route_rec: dict[str, float] = {}
        paths = cast("dict[str, list[dict[str, Any]]]", body.get("paths") or {})
        for name, hits in paths.items():
            ordered: list[tuple[str, int]] = []
            for hit in hits:
                key = parent_keys.get(str(hit.get("parent_id") or ""))
                if key is not None and key not in ordered:
                    ordered.append(key)
            route_rec[name] = recall_at_k(gold, ordered, top_k)
        return (qid, str(q["category"]), rec, fh, missing, None, route_rec, graph_state)
    except Exception as e:  # noqa: BLE001  # 单题环境异常不中断整层
        return (qid, str(q["category"]), 0.0, False, [], repr(e)[:120], {}, "")


async def test_retrieval_quality_report() -> None:
    ds = _load_dataset()
    cfg = cast("dict[str, Any]", ds["dataset"])
    questions = cast("list[dict[str, Any]]", ds["questions"])
    tenant = str(cfg["tenant"])
    dsk = str(cfg["datasource_key"])
    top_k = _declared_top_k(cfg)

    _check_dataset(cfg, questions)

    # gold 预映射:语料本地分块(与服务端同一纯函数)
    corpus_dir = RETR_DIR / str(cfg.get("corpus_dir", "corpus"))
    texts = {p.name: p.read_text(encoding="utf-8") for p in sorted(corpus_dir.glob("*.md"))}
    gold_by_id = _map_gold(questions, texts)

    token = await _login()
    headers = {"Authorization": f"Bearer {token}"}
    if tenant != "default":
        headers["X-Tenant-Id"] = tenant
    async with httpx.AsyncClient(base_url=API_BASE, timeout=120.0) as c:
        await _upload_corpus(c, texts, headers, dsk)
        parent_keys = await _parent_keys(c, headers, dsk)

        # 逐题试跑评分(单题失败不中断:先记异常,末尾统一报告)
        rows = [
            await _probe_question(c, q, headers, dsk, top_k, gold_by_id, parent_keys)
            for q in questions
        ]

    macro_rec = macro([r[2] for r in rows])
    hop_rate = (sum(1 for r in rows if r[3]) / len(rows)) if rows else 0.0
    for qid, cat, rec, fh, missing, err, route_rec, _graph in rows:
        mark = err or f"missing={missing}" if (missing or err) else "hit-all"
        routes = "/".join(f"{name}:{value:.2f}" for name, value in sorted(route_rec.items()))
        print(
            f"[retrieval] {qid} {cat} recall@{top_k}={rec:.2f} "
            f"full_hop={int(fh)} {mark} paths={routes}"
        )
    for category in sorted({r[1] for r in rows}):
        subset = [r for r in rows if r[1] == category]
        cat_hop = sum(1 for r in subset if r[3]) / len(subset)
        print(
            f"RETRIEVAL_EVAL_CATEGORY {category} "
            f"macro_recall@{top_k}={macro([r[2] for r in subset]):.3f} "
            f"full_hop_rate={cat_hop:.3f} n={len(subset)}"
        )
    route_names = sorted({name for r in rows for name in r[6]})
    route_line = " ".join(
        f"{name}={macro([r[6].get(name, 0.0) for r in rows]):.3f}" for name in route_names
    )
    print(
        f"RETRIEVAL_EVAL macro_recall@{top_k}={macro_rec:.3f} "
        f"full_hop_rate={hop_rate:.3f} n={len(rows)}"
    )
    if route_line:
        print(f"RETRIEVAL_EVAL_ROUTES {route_line}")
    # 回归闸:macro Recall@k 下限(链路坏档如向量路死亡/语料失配必破;
    # 语料扩容后单题零命中属合法基线形态,闸门只拦系统性坏档;下限可由题集声明)
    graph_states = sorted({r[7] for r in rows if r[7]})
    if graph_states:
        print(f"RETRIEVAL_EVAL_GRAPH {' '.join(graph_states)}")
    env_errs = [r[0] for r in rows if r[5] is not None]
    assert not env_errs, f"试跑环境异常题: {env_errs}"
    pending = sorted({r[7] for r in rows if r[7] == _INDEX_NOT_READY_STATE})
    assert not pending, "实体抽取作业未清空,图路径停用;等 worker 抽完再跑(否则与基线不可比)"
    floor = min_macro_recall(cfg)
    assert macro_rec >= floor, (
        f"macro Recall@{top_k}={macro_rec:.3f} 低于坏档闸 {floor},检索链路异常"
    )

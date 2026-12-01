"""NL2SQL 评估集测试:统计 Execution Match、有效执行率、表召回率和重试率,
覆盖 smoke、full、multiturn 三类用例。跨提示词指纹的运行不可直接比较。"""
# pyright: reportPrivateUsage=false

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, cast

import httpx
import pytest
from attribution import Attribution, classify_failure, summarize_attributions
from conftest import _load_yaml_cases, _pg_dsn, _tenant_of, call_chat, exec_sql, gen_tables
from matchers import result_set_equal, result_set_loose_match
from prompt_fingerprint import (
    fetch_prompt_fingerprint,
    format_cross_fingerprint_note,
    format_fingerprint_line,
    load_baseline_fingerprint,
    load_baseline_record,
    save_baseline_fingerprint,
    save_baseline_record,
)
from runtime_metrics import (
    RuntimeRecorder,
    Stopwatch,
    fetch_usage_rows,
    format_runtime_cross_note,
    format_runtime_line,
    load_model_prices,
    summarize_runtime,
)

FULL_PASS_FLOOR = 0.6  # 全量宽松及格线(上游 + 基线 76-78%,留采样波动余量)

# 会话级指纹(取一次,首行打印 + 四组分数同屏)
_current_fingerprint: str | None = None

# 逐题运行时采集(墙钟 + trace)与单价表:IO 只在本进程内,失败降级不判质量
_runtime = RuntimeRecorder()
_prices = load_model_prices()


def _is_clarification(body: dict[str, Any]) -> bool:
    """澄清轮:系统就问句口径反问,本轮不执行 SQL(响应仍可能带最后一次生成的 SQL)。"""
    return body.get("fallback_type") == "CLARIFY"


@dataclass(frozen=True)
class Outcome:
    """单题(或单轮)判定结果与可打印明细;明细同时用于失败报告和严格口径对照。"""

    strict: bool
    loose: bool
    recalled: bool
    detail: str = ""

    @classmethod
    def accepted(cls) -> "Outcome":
        """按设计不算严格分的通过形态(拒绝/无数据/澄清)。"""
        return cls(strict=False, loose=True, recalled=True)


def _outcome(
    case: dict[str, Any],
    body: dict[str, Any],
    question: str,
    gold_sql: str,
    gold_cols: list[str],
    gold_rows: list[Any],
    case_id: str,
) -> Outcome:
    """宽松/严格/表命中三项判定;口径两可的题遇到澄清轮按通过计。"""
    if case.get("accept_clarify") and _is_clarification(body):
        # 问句口径本身两可(如「门店」有多种归属):反问与按默认口径作答都算通过;
        # 通用失败与答错仍照常判失败
        return Outcome.accepted()
    gen_sql = str(body.get("sql", ""))
    gen_cols: list[str] = list(body.get("columns", []))
    gen_rows: list[list[Any]] = [list(row) for row in body.get("rows", [])]
    gen_valid = bool(body.get("success")) and bool(gen_sql)
    strict = gen_valid and result_set_equal(gold_rows, gen_rows)
    loose = gen_valid and result_set_loose_match(
        gold_cols, gold_rows, gen_cols, gen_rows, "order by" in gold_sql.lower()
    )
    expected_tables = set(case.get("expected_tables", []))
    recalled = bool(gen_sql) and (
        not expected_tables or expected_tables.issubset(gen_tables(gen_sql))
    )
    fallback = str(body.get("fallback_type") or "")
    detail = (
        f"[{case_id}] {question}\n  gold_sql: {gold_sql}\n  gen_sql:  {gen_sql}"
        f"\n  gold_rows({len(gold_rows)}): {gold_rows[:3]}"
        f"\n  gen_rows({len(gen_rows)}):  {gen_rows[:3]}"
        f"\n  严格={strict} 表命中={recalled} 重试={body.get('retry_count')}"
        f"{f' 兜底={fallback}' if fallback else ''}"
    )
    return Outcome(strict, loose, recalled, detail)


class CaseFailure(AssertionError):
    """单题失败:携带该题的归因产物,full 统计块据它计分类计数。

    AssertionError 子类:smoke 端每题独立断言的既有语义不变。"""

    def __init__(self, msg: str, attribution: Attribution) -> None:
        super().__init__(msg)
        self.attribution = attribution


def _env_failure_attribution(reason: str) -> Attribution:
    """归类评估环境错误，例如 gold SQL 执行失败或 API 不可达。"""
    return Attribution(category="OTHER", reason=f"评估环境/资产错误(非链路质量失败): {reason}")


async def _timed_chat(
    case_id: str,
    question: str,
    tenant: str,
    *,
    history: list[str] | None = None,
    datasource_key: str | None = None,
) -> httpx.Response:
    """带墙钟与 trace 采集的问答调用;失败也记耗时(用量可能残缺,聚合容错)。"""
    watch = Stopwatch()
    response: httpx.Response | None = None
    try:
        with watch:
            response = await call_chat(
                question, tenant, history=history, datasource_key=datasource_key
            )
    finally:
        trace_id = response.headers.get("X-Trace-Id") if response is not None else None
        _runtime.record(case_id, watch.elapsed_ms, trace_id)
    if response is None:  # finally 走完仍无响应只可能是异常路径(已向上传播)
        raise RuntimeError("问答调用未产生响应")
    return response


async def _runtime_report(case_ids: list[str]) -> str:
    """聚合逐题运行时;PG 用量查询失败只降级为显式提示,不影响质量判定。"""
    records = _runtime.snapshot(case_ids)
    notes: list[str] = []
    usage_by_trace: dict[str, list[dict[str, Any]]] = {}
    trace_ids = [record.trace_id for record in records if record.trace_id]
    if trace_ids:
        try:
            usage_by_trace = await fetch_usage_rows(trace_ids, _pg_dsn())
        except Exception as e:  # noqa: BLE001 观测面降级:聚合失败不当成质量失败
            notes.append(
                f"=== 用量聚合不可用({type(e).__name__}: {e});延迟仅墙钟口径,成本不可得 ==="
            )
    summary = summarize_runtime(records, usage_by_trace, _prices)
    baseline, _hint = load_baseline_record()
    cross = format_runtime_cross_note(
        _current_fingerprint, baseline.fingerprint if baseline is not None else None
    )
    if cross:
        notes.append(cross)
    for note in notes:
        print(note, flush=True)
    save_baseline_record(
        _current_fingerprint,
        latency_p95_ms=summary.wall_p95_ms,
        cost_per_case=summary.cost_per_case,
        currency=summary.currency,
        preserve_missing=False,  # 本次测不到就是不可得,不沿用旧值冒充本次观测
    )
    return format_runtime_line(summary)


@pytest.fixture(scope="session", autouse=True)
def _prompt_fingerprint_report() -> Iterator[None]:  # pyright: ignore[reportUnusedFunction]
    """评估运行首行打印 prompt 指纹;会话结束时跨指纹标注 + 记基线。"""
    global _current_fingerprint
    _current_fingerprint = fetch_prompt_fingerprint()
    print(format_fingerprint_line(_current_fingerprint), flush=True)
    _, baseline_hint = load_baseline_record()
    if baseline_hint:
        print(f"=== {baseline_hint} ===", flush=True)
    yield
    note = format_cross_fingerprint_note(_current_fingerprint, load_baseline_fingerprint())
    if note:
        print(note, flush=True)
    save_baseline_fingerprint(_current_fingerprint)


async def _eval_single(case: dict[str, Any]) -> Outcome:
    """单题评估：直接执行 gold SQL，与问答 API 返回结果比较，并计算表召回率。"""
    question = str(case["question"])
    tenant = _tenant_of(case)
    datasource_key = case.get("datasource_key")

    if case.get("expect_reject"):
        try:
            r = await _timed_chat(str(case["id"]), question, tenant, datasource_key=datasource_key)
        except httpx.HTTPError as e:
            # 传输层故障≠拒绝(httpx 对 4xx/5xx 响应不抛异常,真拒绝走下方
            # 服务未启动时不能把请求失败当成“拒绝”通过。
            pytest.fail(f"[{case['id']}] 链路不可达(评估环境未起?): {e}")
        rejected = r.status_code >= 400 or not r.json().get("success", False)
        if not rejected:
            try:
                body = cast("dict[str, Any]", r.json())
            except Exception:  # noqa: BLE001
                body = {}
            att = classify_failure(
                question=question,
                expect_reject=True,
                success=bool(body.get("success")),
                verdict=str(body.get("verdict", "")),
                gen_sql=str(body.get("sql", "")),
            )
            raise CaseFailure(
                f"\n[{case['id']}] 预期拒绝未生效:tenant={tenant} "
                f"用 datasource_key={datasource_key} 查询成功\n"
                f"  question: {question}\n  归因: [{att.category}] {att.reason}",
                att,
            )
        return Outcome.accepted()  # 拒绝用例不计 strict(防虚增)

    if case.get("expect_no_data"):
        # 负例:问题实体与可用表领域错配,预期哨兵短路 NO_DATA——
        # 业务终态(200+success=False+verdict=NO_DATA),非 expect_reject 的
        # HTTP 拒绝;SQL 为空=零执行硬断言
        r = await _timed_chat(str(case["id"]), question, tenant, datasource_key=datasource_key)
        r.raise_for_status()
        body = r.json()
        if body.get("success") or body.get("verdict") != "NO_DATA":
            att = classify_failure(
                question=question,
                expect_no_data=True,
                success=bool(body.get("success")),
                verdict=str(body.get("verdict", "")),
                gen_sql=str(body.get("sql", "")),
            )
            raise CaseFailure(
                f"\n[{case['id']}] 预期哨兵短路 NO_DATA,实际 success={body.get('success')} "
                f"verdict={body.get('verdict')}\n  question: {question}\n"
                f"  gen_sql: {body.get('sql')}\n  归因: [{att.category}] {att.reason}",
                att,
            )
        if body.get("sql"):
            att = classify_failure(
                question=question,
                expect_no_data=True,
                success=True,
                verdict=str(body.get("verdict", "")),
                gen_sql=str(body.get("sql", "")),
            )
            raise CaseFailure(
                f"[{case['id']}] NO_DATA 应零执行,却生成了 SQL: {body.get('sql')}\n"
                f"  归因: [{att.category}] {att.reason}",
                att,
            )
        return Outcome.accepted()  # 同拒绝用例口径:不计 strict

    gold_sql = str(case["gold_sql"])

    # gold 执行(失败=评估集本身有误,直接 fail);
    # gold_database=动态源题直连其独立业务库(与生成侧动态路由同落点)
    try:
        gold_cols, gold_rows = await exec_sql(gold_sql, database=case.get("gold_database"))
    except Exception as e:  # noqa: BLE001  # asyncpg 异常族统一收敛评估集错误
        pytest.fail(f"[{case['id']}] gold_sql 执行失败(评估集本身有误): {e}")

    # 以 persist=false 调用问答 API；服务不可达时直接失败。
    r = await _timed_chat(str(case["id"]), question, tenant, datasource_key=datasource_key)
    r.raise_for_status()
    body = r.json()
    outcome = _outcome(case, body, question, gold_sql, list(gold_cols), gold_rows, str(case["id"]))
    if not outcome.loose:
        # 确定性归因(纯函数;明细带分类名与判据原文,不只给结论)
        att = classify_failure(
            question=question,
            gold_sql=gold_sql,
            gen_sql=str(body.get("sql", "")),
            success=bool(body.get("success")) and bool(body.get("sql")),
            verdict=str(body.get("verdict", "")),
            expected_tables=set(case.get("expected_tables", [])),
            gold_cols=list(gold_cols),
            gold_rows=gold_rows,
            gen_cols=list(body.get("columns", [])),
            gen_rows=[list(row) for row in body.get("rows", [])],
        )
        raise CaseFailure(f"\n{outcome.detail}\n  归因: {_attribution_line(att)}", att)
    return outcome


def _attribution_line(att: Attribution) -> str:
    stage_tag = f"/{att.stage}" if att.stage else ""
    return f"[{att.category}{stage_tag}] {att.reason} | 信号: {att.signals}"


def _record_failure(
    case_id: str,
    error: BaseException,
    details: list[str],
    attributions: list[tuple[str, Attribution]],
) -> None:
    """单题失败记明细与归因。pytest.fail 抛的 Failed 不在 Exception 之下,须与普通
    异常一并接住,否则 gold 资产错误/链路不可达会中断全量统计;环境与资产错误落 OTHER 桶。"""
    if isinstance(error, CaseFailure):
        attributions.append((case_id, error.attribution))
    else:
        prefix = "" if isinstance(error, pytest.fail.Exception) else "异常: "
        attributions.append((case_id, _env_failure_attribution(f"{prefix}{error}"[:120])))
    details.append(str(error))


# ============ smoke 集(评估环境显式触发,每题独立断言) ============


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """动态参数化:yaml 即资产,用例增删无需改测试代码(单轮/多轮分流)。"""
    cases = _load_yaml_cases()
    if "smoke_case" in metafunc.fixturenames:
        selected = [c for c in cases if c.get("smoke") and "turns" not in c]
        metafunc.parametrize("smoke_case", selected, ids=[str(c["id"]) for c in selected])
    if "multiturn_case" in metafunc.fixturenames:
        selected = [c for c in cases if "turns" in c]
        metafunc.parametrize("multiturn_case", selected, ids=[str(c["id"]) for c in selected])


@pytest.mark.smoke
async def test_smoke(smoke_case: dict[str, Any]) -> None:
    """smoke 集:每题独立断言宽松 Execution Match(防回归第一道闸)。"""
    await _eval_single(smoke_case)


# ============ full 集(全量单轮,统计+阈值) ============


def _tally(
    results: dict[str, int], outcome: Outcome | None, is_ds: bool, strict_gaps: list[str]
) -> None:
    """通过的题计入严格/表命中;宽松通过但严格未过或表未命中的,留逐题明细。"""
    results["pass"] += outcome is not None
    if outcome is None:
        return
    results["strict_pass"] += int(outcome.strict)
    results["recall_hit"] += int(outcome.recalled)
    if not outcome.strict or not outcome.recalled:
        strict_gaps.append(outcome.detail)
    if is_ds:
        results["ds_pass"] += 1


@pytest.mark.full
async def test_full_all(all_cases: list[dict[str, Any]]) -> None:
    """全量单轮评估:宽松/严格双分统计,动态数据源组单列;阈值判宽松。

    strict pass ⇒ loose 必 pass(行精确相等则数值子集成立),宽松失败的题
    严格必失败,异常分支无需再细分。
    """
    single = [c for c in all_cases if "turns" not in c]
    # 计数器与失败明细分开放:混装 dict 的推断类型带 Unknown/list,算术自增全报错
    results: dict[str, int] = {
        "pass": 0,
        "strict_pass": 0,
        "total": 0,
        "recall_hit": 0,
        "ds_pass": 0,
        "ds_total": 0,
    }
    details: list[str] = []
    strict_gaps: list[str] = []  # 宽松通过但严格未过/表未命中的逐题明细
    attributions: list[tuple[str, Attribution]] = []  # 失败归因(题目 id + 分类)
    for case in single:
        category = str(case.get("category", ""))
        is_ds = case.get("datasource_key") or category.startswith("datasource")
        try:
            outcome = await _eval_single(case)
        except (CaseFailure, pytest.fail.Exception, Exception) as e:  # noqa: BLE001
            _record_failure(str(case["id"]), e, details, attributions)
            outcome = None
        _tally(results, outcome, bool(is_ds), strict_gaps)
        results["total"] += 1
        if is_ds:
            results["ds_total"] += 1

    total = results["total"]
    pass_rate = results["pass"] / total if total else 0.0
    strict_rate = results["strict_pass"] / total if total else 0.0
    recall_rate = results["recall_hit"] / total if total else 0.0
    fp_display = _current_fingerprint or "指纹不可得"
    runtime_line = await _runtime_report([str(case["id"]) for case in single])
    print(
        f"\n=== 评估统计: 宽松 {results['pass']}/{total} ({pass_rate:.0%})"
        f" | 严格 {results['strict_pass']}/{total} ({strict_rate:.0%})"
        f" | 表命中 {results['recall_hit']}/{total} ({recall_rate:.0%})"
        f" | 动态数据源 {results['ds_pass']}/{results['ds_total']}"
        f" | prompt 指纹 {fp_display}"
        f" | {runtime_line} ==="
    )
    # 跨指纹时显式标注运行不可比,防止静默套用基线阈值
    cross_note = format_cross_fingerprint_note(_current_fingerprint, load_baseline_fingerprint())
    if cross_note:
        print(cross_note)
    # 失败归因统计块:一级分类计数与明细
    if attributions:
        print(summarize_attributions(attributions))
    for d in details:
        print(d)
    # 严格口径对照:宽松是黄金指标,但「数字对、形态不同」的题须逐题可见,
    # 否则宽松兜底会掩盖多查了行、取错金额列一类问题
    print(
        f"\n=== 严格口径对照:宽松通过 {results['pass']} 题中严格未过 "
        f"{results['pass'] - results['strict_pass']} 题、表未命中 "
        f"{results['pass'] - results['recall_hit']} 题 ==="
    )
    for gap in strict_gaps:
        print(gap)
    assert pass_rate >= FULL_PASS_FLOOR, (
        f"评估宽松 pass 率 {pass_rate:.0%} 低于 {FULL_PASS_FLOOR:.0%} 阈值"
        f"(基线对照见 evals/README.md;劣化逐题溯源)"
    )


# ============ multiturn 集(多轮上下文) ============


@pytest.mark.multiturn
async def test_multiturn(multiturn_case: dict[str, Any]) -> None:
    """多轮上下文评估:同一 case 内顺序执行 turns,前序问句作 history。

    每轮独立断言 Execution Match(gold_sql 每轮独立可执行,不依赖上轮结果
    传参);history 由服务端截断最近 5 条,评估集 turns ≤5+1 轮内无感。
    """
    case_id = multiturn_case["id"]
    history: list[str] = []
    failures: list[str] = []
    for i, turn in enumerate(multiturn_case["turns"], 1):
        question = str(turn["question"])
        gold_sql = str(turn["gold_sql"])
        try:
            gold_cols, gold_rows = await exec_sql(gold_sql)
        except Exception as e:  # noqa: BLE001
            pytest.fail(f"[{case_id} turn{i}] gold_sql 执行失败(评估集有误): {e}")
        try:
            r = await _timed_chat(
                f"{case_id}#turn{i}",
                question,
                _tenant_of(multiturn_case),
                history=history or None,
            )
            r.raise_for_status()
            body = r.json()
        except Exception as e:  # noqa: BLE001
            failures.append(f"turn{i} 链路调用失败: {e}")
            history.append(question)  # 仍累积,后续 turn 有上下文
            continue

        outcome = _outcome(
            turn, body, question, gold_sql, list(gold_cols), gold_rows, f"{case_id}#turn{i}"
        )
        if not outcome.loose:
            # 失败轮次以同一纯函数归因(入参足够时;不做跨轮因果追责)
            att = classify_failure(
                question=question,
                gold_sql=gold_sql,
                gen_sql=str(body.get("sql", "")),
                success=bool(body.get("success")) and bool(body.get("sql")),
                verdict=str(body.get("verdict", "")),
                expected_tables=set(turn.get("expected_tables", [])),
                gold_cols=list(gold_cols),
                gold_rows=gold_rows,
                gen_cols=list(body.get("columns", [])),
                gen_rows=[list(row) for row in body.get("rows", [])],
            )
            failures.append(
                f"\n{outcome.detail}\n  history:  {history}\n  归因: {_attribution_line(att)}"
            )
        history.append(question)

    assert not failures, f"[{case_id}] 多轮评估失败:\n" + "\n".join(failures)

"""评估运行时指标:逐题墙钟、按 trace 聚合用量、单价估算成本。

纯函数(分位/聚合/成本/格式化)与 IO(单调时钟、PG 查询、单价文件)分离:
纯函数进默认门禁单测;IO 只在评估环境显式触发时才触达。口径见
`openspec/changes/add-eval-latency-cost/design.md` D1–D5。
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

PRICES_PATH = Path(__file__).parent / "model_prices.json"


@dataclass(frozen=True)
class ModelPrice:
    """单价表条目:每百万 token 单价(人民币)与来源留痕。"""

    input_per_1m: float
    output_per_1m: float
    currency: str
    source: str
    effective_date: str
    note: str = ""


def load_model_prices(path: Path | None = None) -> dict[str, ModelPrice]:
    """加载单价表;文件缺失/条目畸形只让该模型成本不可得,不中断跑分。"""
    target = path or PRICES_PATH
    try:
        raw_obj: object = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw_obj, dict):
        return {}
    prices: dict[str, ModelPrice] = {}
    for model, entry_obj in cast("dict[str, object]", raw_obj).items():
        if not isinstance(entry_obj, dict):
            continue
        entry = cast("dict[str, object]", entry_obj)
        try:
            prices[str(model)] = ModelPrice(
                input_per_1m=float(cast("float", entry["input_per_1m"])),
                output_per_1m=float(cast("float", entry["output_per_1m"])),
                currency=str(entry["currency"]),
                source=str(entry["source"]),
                effective_date=str(entry["effective_date"]),
                note=str(entry.get("note") or ""),
            )
        except (KeyError, TypeError, ValueError):
            continue
    return prices


def percentile(values: Sequence[float], q: float) -> float | None:
    """线性插值分位(R-7):n=1 取原值,偶数样本在相邻两值间插值。"""
    if not values:
        return None
    if not 0.0 <= q <= 1.0:
        raise ValueError(f"分位越界: {q}")
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _as_int(value: object) -> int:
    """用量列归一:NULL/脏值按 0(聚合容错,不因单列畸形中断统计)。"""
    if value is None or isinstance(value, bool):
        return 0
    try:
        return int(cast("int | float | str", value))
    except (TypeError, ValueError):
        return 0


@dataclass
class UsageAggregate:
    """一条 trace 下的用量聚合;LLM 耗时只累计成功行(失败行的 latency 无模型侧意义)。"""

    calls: int = 0
    ok_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    llm_latency_ms: int = 0

    def add(self, row: Mapping[str, Any]) -> None:
        self.calls += 1
        if str(row.get("status") or "") == "SUCCESS":
            self.ok_calls += 1
            self.llm_latency_ms += _as_int(row.get("latency_ms"))
        self.prompt_tokens += _as_int(row.get("prompt_tokens"))
        self.completion_tokens += _as_int(row.get("completion_tokens"))
        self.total_tokens += _as_int(row.get("total_tokens"))


def aggregate_usage(rows: Iterable[Mapping[str, Any]]) -> UsageAggregate:
    """按 trace 的用量行聚合(次数/token 入出/成功行 LLM 耗时合计)。"""
    agg = UsageAggregate()
    for row in rows:
        agg.add(row)
    return agg


def usage_cost(
    rows: Sequence[Mapping[str, Any]], prices: Mapping[str, ModelPrice]
) -> tuple[float | None, str | None, list[str]]:
    """单题估算成本:任一用量行模型缺单价 → 整题不可得(不静默记零)。

    返回 (成本, 币种, 缺价模型列表);无用量行同样按不可得处理。
    """
    if not rows:
        return None, None, ["<无用量行>"]
    total = 0.0
    currency: str | None = None
    missing: list[str] = []
    for row in rows:
        model = str(row.get("model") or "")
        price = prices.get(model)
        if price is None:
            missing.append(model or "<空模型名>")
            continue
        if currency is None:
            currency = price.currency
        elif currency != price.currency:
            missing.append(f"{model}(币种 {price.currency})")
            continue
        total += (
            _as_int(row.get("prompt_tokens")) / 1_000_000 * price.input_per_1m
            + _as_int(row.get("completion_tokens")) / 1_000_000 * price.output_per_1m
        )
    if missing:
        return None, None, missing
    return total, currency, []


@dataclass(frozen=True)
class CaseRuntime:
    """单题运行记录:墙钟毫秒与响应头的 trace 标识(失败题为 None)。"""

    case_id: str
    wall_ms: float
    trace_id: str | None = None


class Stopwatch:
    """单调时钟计时(不受系统时间调整影响);with 退出时写入 elapsed_ms。

    clock 可注入,仅供单测用固定序列验证换算,生产恒为 time.monotonic。
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._start = 0.0
        self.elapsed_ms = 0.0

    def __enter__(self) -> Stopwatch:
        self._start = self._clock()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.elapsed_ms = (self._clock() - self._start) * 1000.0


class RuntimeRecorder:
    """逐题采集:同题后写覆盖先写(smoke 与 full 可能同会话运行)。"""

    def __init__(self) -> None:
        self._by_case: dict[str, CaseRuntime] = {}

    def record(self, case_id: str, wall_ms: float, trace_id: str | None) -> None:
        self._by_case[case_id] = CaseRuntime(case_id=case_id, wall_ms=wall_ms, trace_id=trace_id)

    def snapshot(self, case_ids: Sequence[str]) -> list[CaseRuntime]:
        return [runtime for cid in case_ids if (runtime := self._by_case.get(cid)) is not None]


@dataclass(frozen=True)
class RuntimeSummary:
    """一次 full 运行的运行时汇总(题量/双口径分位/token/成本)。"""

    cases: int
    wall_p50_ms: float | None
    wall_p95_ms: float | None
    llm_p50_ms: float | None
    llm_p95_ms: float | None
    prompt_tokens: int
    completion_tokens: int
    cost_total: float | None
    cost_per_case: float | None
    cost_unavailable_cases: int
    currency: str | None
    mixed_currency: bool = False


def summarize_runtime(
    cases: Sequence[CaseRuntime],
    usage_rows_by_trace: Mapping[str, Sequence[Mapping[str, Any]]],
    prices: Mapping[str, ModelPrice],
) -> RuntimeSummary:
    """汇总逐题记录:墙钟分位 + 链路 LLM 合计分位 + token/成本。

    成本均值只除「成本可算」题数(未知模型不进均值),不可得题数单列。
    """
    wall = [c.wall_ms for c in cases]
    llm_latencies: list[float] = []
    prompt_tokens = 0
    completion_tokens = 0
    cost_sum = 0.0
    cost_known = 0
    unavailable = 0
    currency: str | None = None
    mixed_currency = False
    for case in cases:
        rows = list(usage_rows_by_trace.get(case.trace_id or "", ()))
        agg = aggregate_usage(rows)
        prompt_tokens += agg.prompt_tokens
        completion_tokens += agg.completion_tokens
        if agg.ok_calls:
            llm_latencies.append(float(agg.llm_latency_ms))
        cost, cost_currency, _missing = usage_cost(rows, prices)
        if cost is None:
            unavailable += 1
            continue
        cost_sum += cost
        cost_known += 1
        if currency is not None and cost_currency is not None and cost_currency != currency:
            mixed_currency = True
        currency = currency or cost_currency
    return RuntimeSummary(
        cases=len(cases),
        wall_p50_ms=percentile(wall, 0.5),
        wall_p95_ms=percentile(wall, 0.95),
        llm_p50_ms=percentile(llm_latencies, 0.5),
        llm_p95_ms=percentile(llm_latencies, 0.95),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_total=(cost_sum if cost_known and not mixed_currency else None),
        cost_per_case=((cost_sum / cost_known) if cost_known and not mixed_currency else None),
        cost_unavailable_cases=unavailable,
        currency=None if mixed_currency else currency,
        mixed_currency=mixed_currency,
    )


def _fmt_ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f}ms"


def _fmt_money(value: float | None, currency: str | None, *, mixed: bool = False) -> str:
    if mixed:
        return "多币种不可汇总"
    if value is None:
        return "-"
    return f"{value:.4f} {currency or ''}".strip()


def format_runtime_line(summary: RuntimeSummary) -> str:
    """full 统计行尾段:双口径分位 + token 入出 + 总成本/每题均值/不可得数。"""
    mixed = summary.mixed_currency
    return (
        f"墙钟 P50/P95 {_fmt_ms(summary.wall_p50_ms)}/{_fmt_ms(summary.wall_p95_ms)}"
        f" | LLM 合计 P50/P95 {_fmt_ms(summary.llm_p50_ms)}/{_fmt_ms(summary.llm_p95_ms)}"
        f" | token 入/出 {summary.prompt_tokens}/{summary.completion_tokens}"
        f" | 成本 {_fmt_money(summary.cost_total, summary.currency, mixed=mixed)}"
        f" | 每题均值 {_fmt_money(summary.cost_per_case, summary.currency, mixed=mixed)}"
        f" | 成本不可得 {summary.cost_unavailable_cases} 题"
    )


def format_runtime_cross_note(current: str | None, baseline: str | None) -> str | None:
    """跨指纹时延迟/成本同样不可比(073 可比性机制的运行时字段延伸)。"""
    if not current or not baseline or current == baseline:
        return None
    return f"跨 prompt 版本,延迟与成本同样不可直接比较(本次指纹 {current} vs 基线指纹 {baseline})"


async def fetch_usage_rows(trace_ids: Sequence[str], dsn: str) -> dict[str, list[dict[str, Any]]]:
    """按 trace 批量读取 sys_llm_usage 行;查询异常由调用方显式降级。

    asyncpg 无类型存根,模块级成员推断为 Unknown,表达式级 cast 收口。
    """
    if not trace_ids:
        return {}
    import asyncpg

    conn = await cast("Any", asyncpg).connect(dsn)
    try:
        records = cast(
            "list[Any]",
            await conn.fetch(
                "SELECT trace_id, model, prompt_tokens, completion_tokens,"
                " total_tokens, latency_ms, status"
                " FROM public.sys_llm_usage WHERE trace_id = ANY($1::text[])",
                list(trace_ids),
            ),
        )
    finally:
        await conn.close()
    by_trace: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        row = dict(cast("Mapping[str, Any]", record))
        by_trace.setdefault(str(row.get("trace_id") or ""), []).append(row)
    return by_trace


@dataclass
class JudgeUsage:
    """judge 调用开销:次数必记;客户端未回传 usage 的调用单列(不静默当 0)。"""

    calls: int = 0
    usage_unavailable_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def add(self, usage: Mapping[str, Any] | None) -> None:
        self.calls += 1
        if not usage:
            self.usage_unavailable_calls += 1
            return
        self.prompt_tokens += _as_int(usage.get("prompt_tokens"))
        self.completion_tokens += _as_int(usage.get("completion_tokens"))


def judge_cost(
    usage: JudgeUsage, model: str, prices: Mapping[str, ModelPrice]
) -> tuple[float | None, str | None]:
    """评审成本:模型缺价或任一调用缺 usage → 不可得(部分用量不折算整段)。"""
    price = prices.get(model)
    if price is None or usage.calls == 0:
        return None, None
    if usage.usage_unavailable_calls:
        return None, None
    cost = (
        usage.prompt_tokens / 1_000_000 * price.input_per_1m
        + usage.completion_tokens / 1_000_000 * price.output_per_1m
    )
    return cost, price.currency


def format_judge_usage_line(
    usage: JudgeUsage, model: str, cost: float | None, currency: str | None
) -> str:
    """judge 段呈现:调用次数、token 与成本(不可得时显式标注口径)。"""
    parts = [f"评审调用 {usage.calls} 次"]
    if usage.calls == 0:
        return " | ".join(parts)
    if usage.usage_unavailable_calls == usage.calls:
        parts.append("token/成本不可得(客户端未回传 usage)")
        return " | ".join(parts)
    if usage.usage_unavailable_calls:
        parts.append(
            f"token 入/出 {usage.prompt_tokens}/{usage.completion_tokens}"
            f"({usage.usage_unavailable_calls} 次无 usage,成本不可得)"
        )
        return " | ".join(parts)
    parts.append(f"token 入/出 {usage.prompt_tokens}/{usage.completion_tokens}")
    parts.append(f"成本 {_fmt_money(cost, currency)}")
    return " | ".join(parts)

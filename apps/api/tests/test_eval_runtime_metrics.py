"""评估运行时指标单测(默认门禁):分位/聚合/成本/格式化/基线接入口径。

不依赖评估环境;IO 路径(真实 PG 查询、真实单价文件之外)由纯函数替身覆盖。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from evals.runtime_metrics import (
    CaseRuntime,
    JudgeUsage,
    ModelPrice,
    RuntimeRecorder,
    Stopwatch,
    aggregate_usage,
    format_judge_usage_line,
    format_runtime_cross_note,
    format_runtime_line,
    judge_cost,
    load_model_prices,
    percentile,
    summarize_runtime,
    usage_cost,
)

_PRICE = ModelPrice(
    input_per_1m=0.8,
    output_per_1m=2.0,
    currency="CNY",
    source="test",
    effective_date="2026-11-29",
)
_PRICES = {"qwen-plus": _PRICE}


# ============ 分位 ============


def test_percentile_empty_returns_none() -> None:
    assert percentile([], 0.5) is None


def test_percentile_single_value() -> None:
    assert percentile([42.0], 0.95) == 42.0


def test_percentile_even_samples_interpolates() -> None:
    """偶数样本在相邻两值间线性插值(R-7),不是取中位两值的平均替代品。"""
    assert percentile([10.0, 20.0], 0.5) == 15.0
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.25) == 1.75
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.95) == pytest.approx(3.85)


def test_percentile_rejects_out_of_range() -> None:
    with pytest.raises(ValueError, match="分位越界"):
        percentile([1.0], 1.2)


# ============ 用量聚合 ============


def test_aggregate_usage_sums_tokens_and_success_latency_only() -> None:
    rows = [
        {
            "status": "SUCCESS",
            "latency_ms": 800,
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
        },
        {
            "status": "ERROR",
            "latency_ms": 5000,
            "prompt_tokens": 7,
            "completion_tokens": 0,
            "total_tokens": 7,
        },
    ]
    agg = aggregate_usage(rows)
    assert agg.calls == 2
    assert agg.ok_calls == 1
    assert agg.llm_latency_ms == 800  # 失败行耗时不计入模型侧口径
    assert agg.prompt_tokens == 107
    assert agg.completion_tokens == 20
    assert agg.total_tokens == 127


def test_aggregate_usage_tolerates_malformed_columns() -> None:
    agg = aggregate_usage(
        [{"status": None, "latency_ms": "x", "prompt_tokens": None, "completion_tokens": True}]
    )
    assert agg.calls == 1
    assert agg.llm_latency_ms == 0
    assert agg.prompt_tokens == 0
    assert agg.completion_tokens == 0


# ============ 单价与成本 ============


def test_usage_cost_by_model_split_input_output() -> None:
    rows = [{"model": "qwen-plus", "prompt_tokens": 1_000_000, "completion_tokens": 500_000}]
    cost, currency, missing = usage_cost(rows, _PRICES)
    assert cost == pytest.approx(1.8)  # 1M×0.8 + 0.5M×2
    assert currency == "CNY"
    assert missing == []


def test_usage_cost_unknown_model_is_unavailable_not_zero() -> None:
    rows = [
        {"model": "qwen-plus", "prompt_tokens": 10, "completion_tokens": 10},
        {"model": "mystery", "prompt_tokens": 10, "completion_tokens": 10},
    ]
    cost, currency, missing = usage_cost(rows, _PRICES)
    assert cost is None
    assert currency is None
    assert missing == ["mystery"]


def test_usage_cost_empty_rows_is_unavailable() -> None:
    cost, _, missing = usage_cost([], _PRICES)
    assert cost is None
    assert missing == ["<无用量行>"]


def test_usage_cost_mixed_currency_is_unavailable() -> None:
    prices = {
        "a": _PRICE,
        "b": ModelPrice(1.0, 1.0, "USD", "test", "2026-11-29"),
    }
    rows = [
        {"model": "a", "prompt_tokens": 1, "completion_tokens": 0},
        {"model": "b", "prompt_tokens": 1, "completion_tokens": 0},
    ]
    cost, _, missing = usage_cost(rows, prices)
    assert cost is None
    assert missing and "币种" in missing[0]


def test_load_model_prices_real_file_has_qwen_plus() -> None:
    prices = load_model_prices()
    assert "qwen-plus" in prices
    assert prices["qwen-plus"].currency == "CNY"
    assert prices["qwen-plus"].effective_date


def test_load_model_prices_missing_or_malformed_returns_empty(tmp_path: Path) -> None:
    assert load_model_prices(tmp_path / "absent.json") == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    assert load_model_prices(bad) == {}


def test_load_model_prices_skips_malformed_entries(tmp_path: Path) -> None:
    path = tmp_path / "prices.json"
    path.write_text(
        '{"ok": {"input_per_1m": 1, "output_per_1m": 2, "currency": "CNY",'
        ' "source": "t", "effective_date": "d"}, "bad": {"input_per_1m": 1}}',
        encoding="utf-8",
    )
    prices = load_model_prices(path)
    assert set(prices) == {"ok"}


# ============ 汇总与呈现 ============


def test_summarize_runtime_dual_latency_and_cost() -> None:
    cases = [
        CaseRuntime("a", 100.0, "t1"),
        CaseRuntime("b", 300.0, "t2"),
        CaseRuntime("c", 2000.0, None),  # 链路失败无 trace
    ]
    rows = {
        "t1": [
            {
                "model": "qwen-plus",
                "status": "SUCCESS",
                "latency_ms": 800,
                "prompt_tokens": 1000,
                "completion_tokens": 100,
                "total_tokens": 1100,
            },
            {
                "model": "qwen-plus",
                "status": "ERROR",
                "latency_ms": 5000,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        ],
        "t2": [
            {
                "model": "qwen-plus",
                "status": "SUCCESS",
                "latency_ms": 2000,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        ],
    }
    summary = summarize_runtime(cases, rows, _PRICES)
    assert summary.cases == 3
    assert summary.wall_p50_ms == 300.0
    assert summary.wall_p95_ms == pytest.approx(1830.0)
    assert summary.llm_p50_ms == pytest.approx(1400.0)
    assert summary.llm_p95_ms == pytest.approx(1940.0)
    assert summary.prompt_tokens == 1000
    assert summary.completion_tokens == 100
    assert summary.cost_total == pytest.approx(0.001)
    assert summary.cost_per_case == pytest.approx(0.0005)
    assert summary.cost_unavailable_cases == 1
    assert summary.currency == "CNY"


def test_summarize_runtime_unknown_model_excluded_from_mean() -> None:
    cases = [CaseRuntime("a", 10.0, "t1"), CaseRuntime("b", 20.0, "t2")]
    rows = {
        "t1": [
            {
                "model": "qwen-plus",
                "status": "SUCCESS",
                "latency_ms": 1,
                "prompt_tokens": 1_000_000,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
        ],
        "t2": [
            {
                "model": "mystery",
                "status": "SUCCESS",
                "prompt_tokens": 1_000_000,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
        ],
    }
    summary = summarize_runtime(cases, rows, _PRICES)
    assert summary.cost_total == pytest.approx(0.8)
    assert summary.cost_per_case == pytest.approx(0.8)
    assert summary.cost_unavailable_cases == 1


def test_summarize_runtime_empty_cases() -> None:
    summary = summarize_runtime([], {}, {})
    assert summary.cases == 0
    assert summary.wall_p50_ms is None
    assert summary.cost_total is None
    line = format_runtime_line(summary)
    assert "墙钟 P50/P95 -/-" in line
    assert "成本不可得 0 题" in line


def test_runtime_line_has_all_required_fields() -> None:
    summary = summarize_runtime([CaseRuntime("a", 1.0, None)], {}, _PRICES)
    line = format_runtime_line(summary)
    for field in ("墙钟 P50/P95", "LLM 合计 P50/P95", "token 入/出", "成本", "每题均值"):
        assert field in line


def test_runtime_cross_note() -> None:
    assert format_runtime_cross_note("a", "a") is None
    assert format_runtime_cross_note(None, "a") is None
    note = format_runtime_cross_note("a", "b")
    assert note is not None
    assert "延迟与成本同样不可直接比较" in note


# ============ 计时与采集 ============


def test_stopwatch_uses_injected_clock() -> None:
    ticks: Iterator[float] = iter([10.0, 10.25])
    watch = Stopwatch(clock=lambda: next(ticks))
    with watch:
        pass
    assert watch.elapsed_ms == pytest.approx(250.0)


def test_recorder_snapshot_keeps_requested_order_and_overwrites() -> None:
    recorder = RuntimeRecorder()
    recorder.record("a", 1.0, "t1")
    recorder.record("b", 2.0, "t2")
    recorder.record("a", 3.0, None)
    snapshot = recorder.snapshot(["b", "a", "missing"])
    assert [c.case_id for c in snapshot] == ["b", "a"]
    assert snapshot[1].wall_ms == 3.0
    assert snapshot[1].trace_id is None


# ============ judge 开销 ============


def test_judge_usage_counts_and_cost() -> None:
    usage = JudgeUsage()
    usage.add({"prompt_tokens": 1000, "completion_tokens": 500})
    usage.add({"prompt_tokens": 0, "completion_tokens": 0})
    cost, currency = judge_cost(usage, "qwen-plus", _PRICES)
    assert cost == pytest.approx(0.0018)
    assert currency == "CNY"
    line = format_judge_usage_line(usage, "qwen-plus", cost, currency)
    assert "评审调用 2 次" in line
    assert "token 入/出 1000/500" in line
    assert "成本 0.0018 CNY" in line


def test_judge_usage_partial_missing_makes_cost_unavailable() -> None:
    usage = JudgeUsage()
    usage.add({"prompt_tokens": 10, "completion_tokens": 5})
    usage.add(None)
    cost, currency = judge_cost(usage, "qwen-plus", _PRICES)
    assert cost is None
    line = format_judge_usage_line(usage, "qwen-plus", cost, currency)
    assert "1 次无 usage" in line and "成本不可得" in line


def test_judge_usage_all_missing_and_unknown_model() -> None:
    usage = JudgeUsage()
    usage.add(None)
    assert judge_cost(usage, "qwen-plus", _PRICES) == (None, None)
    line = format_judge_usage_line(usage, "qwen-plus", None, None)
    assert "客户端未回传 usage" in line
    known = JudgeUsage()
    known.add({"prompt_tokens": 1, "completion_tokens": 1})
    assert judge_cost(known, "mystery", _PRICES) == (None, None)


def test_summarize_runtime_mixed_currency_is_not_summed() -> None:
    """跨题币种混合时总成本/均值不可汇总(不把 USD 累加进 CNY 标签)。"""
    usd = ModelPrice(
        input_per_1m=1.0,
        output_per_1m=1.0,
        currency="USD",
        source="test",
        effective_date="2026-11-29",
    )
    cases = [CaseRuntime("a", 1.0, "t1"), CaseRuntime("b", 2.0, "t2")]
    rows = {
        "t1": [{"model": "qwen-plus", "prompt_tokens": 1_000_000, "completion_tokens": 0}],
        "t2": [{"model": "usd-model", "prompt_tokens": 1_000_000, "completion_tokens": 0}],
    }
    summary = summarize_runtime(cases, rows, {**_PRICES, "usd-model": usd})
    assert summary.mixed_currency is True
    assert summary.cost_total is None and summary.cost_per_case is None
    assert summary.currency is None
    assert "多币种不可汇总" in format_runtime_line(summary)

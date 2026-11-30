"""评估器 prompt 指纹接线单测(默认门禁):输出口径与取数降级。

不依赖评估环境;指纹算法本身由 agent 侧 test_prompt_fingerprint 守护
(含 monkeypatch 资产构造两枚不同指纹),本文件只测评估输出与基线存取。
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

import evals.prompt_fingerprint as fpmod
from evals.prompt_fingerprint import (
    FINGERPRINT_UNAVAILABLE,
    fetch_prompt_fingerprint,
    format_cross_fingerprint_note,
    format_fingerprint_line,
    load_baseline_fingerprint,
    load_baseline_record,
    save_baseline_fingerprint,
    save_baseline_record,
)

# ============ 输出口径 ============


def test_fingerprint_line_shows_value() -> None:
    assert format_fingerprint_line("deadbeef") == "=== prompt 指纹: deadbeef ==="


def test_fingerprint_line_unavailable_is_explicit() -> None:
    line = format_fingerprint_line(None)
    assert FINGERPRINT_UNAVAILABLE in line
    assert "prompt 指纹" in line


def test_cross_note_two_different_fingerprints() -> None:
    """构造两个不同指纹 → 输出含不可比标注与两侧指纹(3.3)。"""
    note = format_cross_fingerprint_note("deadbeef", "cafebabe")
    assert note is not None
    assert "跨 prompt 版本,通过率不可直接比较" in note
    assert "deadbeef" in note and "cafebabe" in note


def test_cross_note_same_fingerprint_silent() -> None:
    assert format_cross_fingerprint_note("deadbeef", "deadbeef") is None


def test_cross_note_missing_side_silent() -> None:
    """任一侧不可得:不误报不可比(也不得静默判劣化)。"""
    assert format_cross_fingerprint_note(None, "deadbeef") is None
    assert format_cross_fingerprint_note("deadbeef", None) is None
    assert format_cross_fingerprint_note(None, None) is None


# ============ 取数降级 ============


def test_fetch_returns_none_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fpmod, "_INTERNAL_TOKEN", "")
    assert fetch_prompt_fingerprint() is None


def test_fetch_returns_none_on_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_a: object, **_kw: object) -> object:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(fpmod, "_INTERNAL_TOKEN", "tok")
    monkeypatch.setattr(fpmod.httpx, "get", _boom)
    assert fetch_prompt_fingerprint() is None


def test_fetch_returns_none_on_bad_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Resp:
        status_code = 200

        def json(self) -> list[str]:
            return ["not-a-dict"]

    def _get(*_a: object, **_kw: object) -> _Resp:
        return _Resp()

    monkeypatch.setattr(fpmod, "_INTERNAL_TOKEN", "tok")
    monkeypatch.setattr(fpmod.httpx, "get", _get)
    assert fetch_prompt_fingerprint() is None


def test_fetch_returns_fingerprint_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Resp:
        status_code = 200

        def json(self) -> dict[str, str]:
            return {"prompt_fingerprint": "abcd1234"}

    def _get(*_a: object, **_kw: object) -> _Resp:
        return _Resp()

    monkeypatch.setattr(fpmod, "_INTERNAL_TOKEN", "tok")
    monkeypatch.setattr(fpmod.httpx, "get", _get)
    assert fetch_prompt_fingerprint() == "abcd1234"


# ============ 基线存取 ============


def test_baseline_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fpmod, "_BASELINE_PATH", tmp_path / "fp.txt")
    monkeypatch.delenv("KM_EVAL_BASELINE_FINGERPRINT", raising=False)
    assert load_baseline_fingerprint() is None
    save_baseline_fingerprint("aaaa1111")
    assert load_baseline_fingerprint() == "aaaa1111"


def test_baseline_env_overrides_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fpmod, "_BASELINE_PATH", tmp_path / "fp.txt")
    monkeypatch.delenv("KM_EVAL_BASELINE_FINGERPRINT", raising=False)
    save_baseline_fingerprint("aaaa1111")
    monkeypatch.setenv("KM_EVAL_BASELINE_FINGERPRINT", "bbbb2222")
    assert load_baseline_fingerprint() == "bbbb2222"


def test_baseline_skip_save_when_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fpmod, "_BASELINE_PATH", tmp_path / "fp.txt")
    monkeypatch.delenv("KM_EVAL_BASELINE_FINGERPRINT", raising=False)
    save_baseline_fingerprint("aaaa1111")
    save_baseline_fingerprint(None)  # 不可得时不清除既有基线
    assert load_baseline_fingerprint() == "aaaa1111"


# ============ JSON 基线记录(add-eval-latency-cost D4) ============


def test_baseline_record_roundtrip_with_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fpmod, "_BASELINE_PATH", tmp_path / "baseline.json")
    monkeypatch.delenv("KM_EVAL_BASELINE_FINGERPRINT", raising=False)
    save_baseline_record("aaaa1111", latency_p95_ms=1234.5, cost_per_case=0.0005, currency="CNY")
    record, hint = load_baseline_record()
    assert hint is None
    assert record is not None
    assert record.fingerprint == "aaaa1111"
    assert record.latency_p95_ms == 1234.5
    assert record.cost_per_case == 0.0005
    assert record.currency == "CNY"
    assert record.recorded_at


def test_baseline_legacy_bare_text_is_no_baseline_with_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "fp.txt"
    path.write_text("deadbeef\n", encoding="utf-8")
    monkeypatch.setattr(fpmod, "_BASELINE_PATH", path)
    monkeypatch.delenv("KM_EVAL_BASELINE_FINGERPRINT", raising=False)
    record, hint = load_baseline_record()
    assert record is None
    assert hint is not None and "旧裸指纹格式" in hint
    assert load_baseline_fingerprint() is None


def test_baseline_fingerprint_save_preserves_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fpmod, "_BASELINE_PATH", tmp_path / "baseline.json")
    monkeypatch.delenv("KM_EVAL_BASELINE_FINGERPRINT", raising=False)
    save_baseline_record("aaaa1111", latency_p95_ms=9.0, cost_per_case=0.1, currency="CNY")
    save_baseline_fingerprint("aaaa1111")
    record, _ = load_baseline_record()
    assert record is not None
    assert record.latency_p95_ms == 9.0
    assert record.cost_per_case == 0.1
    assert record.currency == "CNY"


def test_baseline_record_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fpmod, "_BASELINE_PATH", tmp_path / "baseline.json")
    monkeypatch.delenv("KM_EVAL_BASELINE_FINGERPRINT", raising=False)
    save_baseline_record("aaaa1111", latency_p95_ms=9.0)
    monkeypatch.setenv("KM_EVAL_BASELINE_FINGERPRINT", "bbbb2222")
    record, hint = load_baseline_record()
    assert record is not None and record.fingerprint == "bbbb2222"
    assert record.latency_p95_ms is None  # CI 注入只带指纹
    assert hint is None


def test_baseline_full_run_clears_unmeasured_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """full 运行测不到成本时不得沿用旧值(不可得当次如实落空)。"""
    monkeypatch.setattr(fpmod, "_BASELINE_PATH", tmp_path / "baseline.json")
    monkeypatch.delenv("KM_EVAL_BASELINE_FINGERPRINT", raising=False)
    save_baseline_record("aaaa1111", latency_p95_ms=9.0, cost_per_case=0.1, currency="CNY")
    save_baseline_record("aaaa1111", latency_p95_ms=2.0, preserve_missing=False)
    record, _ = load_baseline_record()
    assert record is not None
    assert record.latency_p95_ms == 2.0
    assert record.cost_per_case is None and record.currency is None

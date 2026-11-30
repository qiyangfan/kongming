"""评估器 prompt 指纹接线:取指纹、打印、跨指纹可比性判定。

指纹算法单源在 agent `kongming_agent.prompt_fingerprint`(本模块不重写);
这里只做取数(HTTP 内省端点)、上次基线存取与输出口径。指纹不可得时
显式标注,SHALL NOT 静默跳过;跨指纹比对标注不可比,SHALL NOT 静默
套用劣化红线(ai-eval spec「Prompt 版本指纹」)。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import httpx

EVAL_DIR = Path(__file__).parent

# agent 内省端点(ADR-002:与 /internal/* 同款 X-Internal-Token 守门)
AGENT_BASE = os.getenv("KM_EVAL_AGENT_BASE", "http://127.0.0.1:8001")
_INTERNAL_TOKEN = os.getenv("KM_EVAL_INTERNAL_TOKEN") or os.getenv("KM_INTERNAL_TOKEN", "")

# 指纹不可得的显式标注(SHALL NOT 静默跳过)
FINGERPRINT_UNAVAILABLE = "指纹不可得"

# 上次基线指纹(本地运行记录;KM_EVAL_BASELINE_FINGERPRINT 显式覆盖,供 CI 注入)
# 文件为 JSON:{"fingerprint","latency_p95_ms","cost_per_case","currency","recorded_at"};
# 旧裸指纹格式按「无基线」处理并提示迁移,不猜测解析(D4)。
_BASELINE_PATH = EVAL_DIR / ".baseline_fingerprint"

_BASELINE_LEGACY_HINT = (
    "基线文件为旧裸指纹格式,已按「无基线」处理;下次运行结束后自动改写为 JSON"
    "(含延迟/成本),不猜测解析旧值"
)


@dataclass(frozen=True)
class BaselineRecord:
    """本地基线记录:指纹为必需项,延迟/成本为可缺省观测字段。"""

    fingerprint: str
    latency_p95_ms: float | None = None
    cost_per_case: float | None = None
    currency: str | None = None
    recorded_at: str | None = None


def fetch_prompt_fingerprint(timeout: float = 5.0) -> str | None:
    """取 agent prompt 资产指纹;不可达/无令牌/报文畸形 → None。

    指纹身份来自正在被评估的 agent 进程(HTTP 内省),而非本地重算——
    本地源与运行部署不一致时仍以运行侧为准。
    """
    if not _INTERNAL_TOKEN:
        return None
    try:
        resp = httpx.get(
            f"{AGENT_BASE.rstrip('/')}/internal/prompt-fingerprint",
            headers={"X-Internal-Token": _INTERNAL_TOKEN},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        data: object = resp.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    payload = cast("dict[str, object]", data)
    fp = payload.get("prompt_fingerprint")
    return fp if isinstance(fp, str) and fp else None


def format_fingerprint_line(fp: str | None) -> str:
    """评估运行首行指纹展示(与四组分数同屏);不可得时显式标注。"""
    return f"=== prompt 指纹: {fp if fp else FINGERPRINT_UNAVAILABLE} ==="


def format_cross_fingerprint_note(current: str | None, baseline: str | None) -> str | None:
    """跨指纹判定输出:两侧皆有且不同 → 不可比标注(列两侧指纹);其余 None。"""
    if not current or not baseline or current == baseline:
        return None
    return f"跨 prompt 版本,通过率不可直接比较(本次指纹 {current} vs 基线指纹 {baseline})"


def _optional_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(cast("float | int", value))
    except (TypeError, ValueError):
        return None


def load_baseline_record() -> tuple[BaselineRecord | None, str | None]:
    """读取上次基线:返回 (记录, 迁移提示);旧裸格式视为无基线并附带提示。"""
    env_fp = os.getenv("KM_EVAL_BASELINE_FINGERPRINT", "").strip()
    if env_fp:
        return BaselineRecord(fingerprint=env_fp), None
    try:
        raw = _BASELINE_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return None, None
    if not raw:
        return None, None
    try:
        parsed: object = json.loads(raw)
    except ValueError:
        return None, _BASELINE_LEGACY_HINT
    if not isinstance(parsed, dict):
        return None, _BASELINE_LEGACY_HINT
    payload = cast("dict[str, object]", parsed)
    fingerprint = payload.get("fingerprint")
    if not isinstance(fingerprint, str) or not fingerprint:
        return None, _BASELINE_LEGACY_HINT
    currency = payload.get("currency")
    recorded_at = payload.get("recorded_at")
    return (
        BaselineRecord(
            fingerprint=fingerprint,
            latency_p95_ms=_optional_float(payload.get("latency_p95_ms")),
            cost_per_case=_optional_float(payload.get("cost_per_case")),
            currency=currency if isinstance(currency, str) else None,
            recorded_at=recorded_at if isinstance(recorded_at, str) else None,
        ),
        None,
    )


def load_baseline_fingerprint() -> str | None:
    """上次基线指纹:KM_EVAL_BASELINE_FINGERPRINT 显式优先,否则读本地记录。"""
    record, _ = load_baseline_record()
    return record.fingerprint if record is not None else None


def save_baseline_record(
    fingerprint: str | None,
    *,
    latency_p95_ms: float | None = None,
    cost_per_case: float | None = None,
    currency: str | None = None,
    preserve_missing: bool = True,
) -> None:
    """保存基线(JSON);preserve_missing 时同指纹缺省观测字段沿用上次值。

    full 运行落基线须 preserve_missing=False:本次成本不可得就是不可得,
    不得沿用旧值冒充本次观测。指纹不可得时保留已有基线。
    """
    if not fingerprint:
        return
    previous, _hint = load_baseline_record()
    if preserve_missing and previous is not None and previous.fingerprint == fingerprint:
        latency_p95_ms = latency_p95_ms if latency_p95_ms is not None else previous.latency_p95_ms
        cost_per_case = cost_per_case if cost_per_case is not None else previous.cost_per_case
        currency = currency or previous.currency
    payload: dict[str, object] = {
        "fingerprint": fingerprint,
        "latency_p95_ms": latency_p95_ms,
        "cost_per_case": cost_per_case,
        "currency": currency,
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    _BASELINE_PATH.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")


def save_baseline_fingerprint(fp: str | None) -> None:
    """仅更新指纹(观测字段同指纹沿用);无法读取指纹时保留已有基线。"""
    save_baseline_record(fp)

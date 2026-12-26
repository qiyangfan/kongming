"""将 SQL 防火墙与数据范围测试资产导出为确定性基线 JSON,供不同校验引擎
逐例对拍。用例顺序和 JSON 格式固定,以便比较文件差异。

用例清单单源在 kongming.sqlfw.case_corpus(与 test_sqlfw_firewall 共用),
本脚本只负责现算期望并冻结;FW_BLOCK 带前缀对拍无意义,统一忽略前缀。"""

import json
import logging
import sys
from pathlib import Path
from typing import Any, cast

# 保证 kongming/tests/evals 可导入(scripts/ 直跑形态)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kongming.datascope import rewrite
from kongming.datascope.models import FilterType, ScopeFilter
from kongming.sqlfw import firewall
from kongming.sqlfw.case_corpus import (
    FW_BLOCK,
    FW_PASS,
    RESERVED_BLOCK,
    RESERVED_PASS,
    REWRITE_SQLS,
    SCOPE_ALLOWED,
    SCOPE_BLOCK,
    SCOPE_PASS,
    TWIN_ALLOWED,
    TWIN_CASES,
)

DEFAULT_OUT = Path(__file__).resolve().parents[2] / (
    "packages/liannu/tests/fixtures/kongming_baseline.json"
)

# 每条改写用例统一冻两种意图(USER_EQ / DEPT_IN),绑定值固定
REWRITE_FILTERS: list[dict[str, Any]] = [
    {"filter_type": "USER_EQ", "column": "create_by", "values": ["u-1"]},
    {"filter_type": "DEPT_IN", "column": "dept_id", "values": ["d1", "d2"]},
]

# ── 引擎独有的深嵌套用例 ──

DEPTH_CASES: list[dict[str, Any]] = [
    # 子查询嵌套 40 层 > 默认上限 32:预扫描拦截,不进 sqlglot
    {
        "id": "depth_subq_40_default",
        "sql": "SELECT *" + " FROM (" * 40 + "t" + ")" * 40,
        "max_depth": None,  # 默认上限
        "expect_reason_prefix": "DEPTH_EXCEEDED",
    },
    # 函数嵌套绕过深度预扫描后,仍须将解析器递归异常转换为受控错误。
    {
        "id": "depth_expr_60_prescan_bypassed",
        "sql": "SELECT " + "abs(" * 60 + "1" + ")" * 60,
        "max_depth": 200,
        "expect_reason_prefix": "DEPTH_EXCEEDED",
    },
]


def _verdict_dict(passed: bool, reason: str | None) -> dict[str, Any]:
    return {"passed": passed, "reason": reason}


def _builtin_case(sql: str, allowed: list[str] | None, with_rewrite: bool) -> dict[str, Any]:
    """单用例:内置实现现算期望(与引擎 replay 的键位约定一致)。"""
    expect: dict[str, Any] = {}
    v = firewall.check(sql)
    expect["check"] = _verdict_dict(v.passed, v.reason)
    if allowed is not None:
        v2 = firewall.check_schema_scope(sql, set(allowed))
        expect["check_schema_scope"] = _verdict_dict(v2.passed, v2.reason)
    v3 = firewall.check_reserved_tables(sql)
    expect["check_reserved_tables"] = _verdict_dict(v3.passed, v3.reason)

    # 只记录解析成功后的主表引用;解析失败时省略该字段。
    try:
        ref = rewrite.extract_main_table_ref(sql)
        expect["main_table_ref"] = {"ref": list(ref) if ref is not None else None}
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).debug("extract_main_table_ref 异常,跳过冻结: %r", sql[:80])

    # 只记录成功的改写结果;其余解析结果由 check 字段描述。
    if with_rewrite:
        apply_out: list[dict[str, Any]] = []
        for flt_spec in REWRITE_FILTERS:
            flt = ScopeFilter(
                type=FilterType(flt_spec["filter_type"]),
                column=flt_spec["column"],
                values=list(flt_spec["values"]),
            )
            try:
                new_sql, params = rewrite.apply_filter(sql, flt)
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).debug(
                    "apply_filter 异常,跳过冻结: %r %s", sql[:80], flt_spec["filter_type"]
                )
                continue
            apply_out.append(
                {
                    "filter_type": flt_spec["filter_type"],
                    "column": flt_spec["column"],
                    "values": flt_spec["values"],
                    "sql": new_sql,
                    "params": params,
                }
            )
        expect["apply_filters"] = apply_out
    return {"sql": sql, "allowed_schemas": allowed, "expect": expect}


def _eval_gold_sqls() -> list[tuple[str, str]]:
    """读取评测用 gold SQL,供 check 和 reserved 规则判断。"""
    import yaml

    evals_dir = Path(__file__).resolve().parent.parent / "evals"
    out: list[tuple[str, str]] = []
    for yml in sorted(evals_dir.glob("*.yaml")):
        data = cast("list[object] | None", yaml.safe_load(yml.read_text(encoding="utf-8")))
        for item in data or []:
            if not isinstance(item, dict):
                continue
            gold = cast("dict[str, object]", item).get("gold_sql")
            if gold:
                out.append((f"eval_{yml.stem}", str(gold)))
    return out


def build() -> dict[str, Any]:
    cases: list[dict[str, Any]] = []

    for i, sql in enumerate(FW_PASS):
        c = _builtin_case(sql, None, with_rewrite=False)
        c["id"] = f"fw_pass_{i:02d}"
        cases.append(c)
    for i, (sql, _reason) in enumerate(FW_BLOCK):  # 前缀仅测试消费,对拍忽略
        c = _builtin_case(sql, None, with_rewrite=False)
        c["id"] = f"fw_block_{i:02d}"
        cases.append(c)
    for i, sql in enumerate(SCOPE_PASS):
        c = _builtin_case(sql, SCOPE_ALLOWED, with_rewrite=False)
        c["id"] = f"scope_pass_{i:02d}"
        cases.append(c)
    for i, (sql, _schema) in enumerate(SCOPE_BLOCK):
        c = _builtin_case(sql, SCOPE_ALLOWED, with_rewrite=False)
        c["id"] = f"scope_block_{i:02d}"
        cases.append(c)
    for i, sql in enumerate(TWIN_CASES):
        c = _builtin_case(sql, TWIN_ALLOWED, with_rewrite=False)
        c["id"] = f"scope_twin_{i:02d}"
        cases.append(c)
    for i, sql in enumerate(RESERVED_BLOCK):
        c = _builtin_case(sql, None, with_rewrite=False)
        c["id"] = f"res_block_{i:02d}"
        cases.append(c)
    for i, sql in enumerate(RESERVED_PASS):
        c = _builtin_case(sql, None, with_rewrite=False)
        c["id"] = f"res_pass_{i:02d}"
        cases.append(c)
    for i, sql in enumerate(REWRITE_SQLS):
        c = _builtin_case(sql, None, with_rewrite=True)
        c["id"] = f"rewrite_{i:02d}"
        cases.append(c)
    for prefix, sql in _eval_gold_sqls():
        c = _builtin_case(sql, None, with_rewrite=False)
        c["id"] = f"{prefix}_{len(cases):03d}"
        cases.append(c)

    return {
        "schema_version": 1,
        "generator": "kongming apps/api/scripts/export_sqlguard_fixtures.py",
        "cases": cases,
        "depth_cases": DEPTH_CASES,
    }


def main() -> None:
    # 期望值源强制内置路径:任何模式下冻结的都是「内置实现」的行为,
    # 引擎模式(如 KM_SQLGUARD_MODE=primary)下运行不得改变期望值来源
    from kongming.sqlfw import guard

    guard.configure("builtin")
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT
    data = build()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    n_filters = sum(len(c["expect"].get("apply_filters", [])) for c in data["cases"])
    print(
        f"对拍基线已冻结: {out_path}\n"
        f"  cases={len(data['cases'])} depth_cases={len(data['depth_cases'])} "
        f"apply_filters={n_filters}"
    )


if __name__ == "__main__":
    main()

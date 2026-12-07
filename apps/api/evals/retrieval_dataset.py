"""检索评测集结构自检(纯函数,零 IO):跳型期望、题量与多跳下限、top_k 与坏档闸下限。

harness 与默认门禁单测共用本模块,避免两处各写一份判定。题集用声明字段表达
期望:expect_categories(缺省三类)、min_questions、min_multihop、top_k、
min_macro_recall(缺省 0.5);缺省值与既有题集口径一致,声明后行为不变。
所有声明在启动前校验,类型/范围非法一律抛 DatasetInvalid(不落到试跑阶段才炸)。
"""

from collections.abc import Mapping, Sequence
from typing import Any, cast

DEFAULT_CATEGORIES: tuple[str, ...] = ("single_hop", "multi_hop_doc", "multi_hop_cross")
DEFAULT_MIN_QUESTIONS = 12
DEFAULT_MIN_MULTIHOP = 5
DEFAULT_MIN_MACRO_RECALL = 0.5
DEFAULT_TOP_K = 5
# 试跑端点 parent_top_k 的硬上限(超过会整层 422)
MAX_TOP_K = 20


class DatasetInvalid(ValueError):
    """评测集不满足结构或门禁要求;harness 转 pytest.UsageError,单测直接断言。"""


def _as_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise DatasetInvalid(f"{field} 必须是整数,实际 {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as e:
        raise DatasetInvalid(f"{field} 必须是整数,实际 {value!r}") from e


def _as_ratio(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise DatasetInvalid(f"{field} 必须是 0–1 的数值,实际 {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError) as e:
        raise DatasetInvalid(f"{field} 必须是 0–1 的数值,实际 {value!r}") from e
    if not 0.0 <= number <= 1.0:
        raise DatasetInvalid(f"{field} 必须在 0–1 之间,实际 {number}")
    return number


def expected_categories(cfg: Mapping[str, Any]) -> tuple[str, ...]:
    """题集声明的跳型集合;未声明时缺省三类。"""
    declared = cfg.get("expect_categories")
    if declared is None:
        return DEFAULT_CATEGORIES
    if not isinstance(declared, list) or not declared:
        raise DatasetInvalid("expect_categories 必须是非空字符串列表")
    names: list[str] = []
    for item in cast("list[object]", declared):
        if not isinstance(item, str) or not item.strip():
            raise DatasetInvalid(f"expect_categories 含非法跳型名: {item!r}")
        names.append(item)
    return tuple(names)


def min_macro_recall(cfg: Mapping[str, Any]) -> float:
    """坏档闸下限;缺省 0.5,外部基准可按其实测难度声明。"""
    if "min_macro_recall" not in cfg:
        return DEFAULT_MIN_MACRO_RECALL
    return _as_ratio(cfg["min_macro_recall"], "min_macro_recall")


def top_k(cfg: Mapping[str, Any]) -> int:
    """题集 top_k(缺省 5);必须落在试跑端点支持范围内。"""
    value = cfg.get("top_k", DEFAULT_TOP_K)
    number = _as_int(value, "top_k")
    if not 1 <= number <= MAX_TOP_K:
        raise DatasetInvalid(f"top_k 必须在 1–{MAX_TOP_K} 之间(试跑端点上限),实际 {number}")
    return number


def check_dataset(cfg: Mapping[str, Any], questions: Sequence[Mapping[str, Any]]) -> None:
    """跳型覆盖 + 题量/多跳下限 + top_k/坏档闸声明校验;任一不满足抛 DatasetInvalid。"""
    try:
        present = {str(q["category"]) for q in questions}
    except KeyError as e:
        raise DatasetInvalid(f"题目缺 category 字段: {e}") from e
    missing = sorted(set(expected_categories(cfg)) - present)
    if missing:
        raise DatasetInvalid(f"评测集缺跳型: {missing}")
    multihop = [q for q in questions if str(q["category"]).startswith("multi_hop")]
    floor_questions = _as_int(cfg.get("min_questions", DEFAULT_MIN_QUESTIONS), "min_questions")
    if len(questions) < floor_questions:
        raise DatasetInvalid(f"题量低于下限({floor_questions})")
    floor_multihop = _as_int(cfg.get("min_multihop", DEFAULT_MIN_MULTIHOP), "min_multihop")
    if len(multihop) < floor_multihop:
        raise DatasetInvalid(f"多跳题数低于下限({floor_multihop})")
    top_k(cfg)
    min_macro_recall(cfg)

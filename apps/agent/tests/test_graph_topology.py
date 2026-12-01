"""覆盖图节点路由、重试计数和终止条件。"""

# pyright: reportPrivateUsage=false
# 测试惯例:路由函数为模块私有实现细节,测试直引锁死拓扑契约(仓库约定,不改名)

from kongming_agent.graph.build import (
    MAX_RETRY,
    _after_execute,
    _after_generate,
    _after_selfheal,
    _after_understand,
    _after_validate,
)
from kongming_agent.graph.state import ExecutionResult, ValidationResult

BLOCKED = ExecutionResult(verdict="BLOCKED", reason="BLOCKED_ROOT: Delete")
FAILED = ExecutionResult(verdict="ERROR", reason="column goods.missing does not exist")
PASSED = ExecutionResult(verdict="PASS")


def test_execute_error_goes_to_selfheal_not_generate() -> None:
    assert _after_execute({"execution": FAILED}) == "selfheal"


def test_execute_blocked_goes_direct_fail() -> None:
    """权限/策略拦截直接终态(不耗重试配额)。"""
    assert _after_execute({"execution": BLOCKED}) == "fail"


def test_execute_success_goes_to_summarize() -> None:
    assert _after_execute({"execution": PASSED}) == "summarize"


def test_validate_permission_block_goes_direct_fail() -> None:
    v = ValidationResult(passed=False, permission_block=True, reason="BLOCKED_ROOT: Delete")
    assert _after_validate({"validation": v}) == "fail"


def test_validate_retryable_failure_goes_to_selfheal() -> None:
    v = ValidationResult(passed=False, reason="PARSE_ERROR: syntax")
    assert _after_validate({"validation": v}) == "selfheal"


def test_validate_pass_goes_to_execute() -> None:
    assert _after_validate({"validation": ValidationResult(passed=True)}) == "execute"


def test_generate_sentinel_short_circuit_goes_fail() -> None:
    """哨兵短路产物(end_reason=no_data)直达 fail 终态,不进 validate/execute。"""
    assert _after_generate({"end_reason": "no_data"}) == "fail"


def test_generate_sentinel_with_doc_table_cue_goes_doc_answer() -> None:
    """哨兵无表 + 文档命中 + 表格线索:转到文档回答,不被数据态吞掉。"""
    state = {
        "end_reason": "no_data",
        "question": "价目表中 Alpha 的押金和数量是多少?",
        "doc_hints": [{"source_ref": "价目表.md §1", "content": "Alpha 700 元 3"}],
    }
    assert _after_generate(state) == "doc_answer"  # type: ignore[arg-type]


def test_generate_sentinel_without_table_cue_stays_fail() -> None:
    state = {
        "end_reason": "no_data",
        "question": "员工总数",
        "doc_hints": [{"source_ref": "公告.md §1", "content": "门店营业时间"}],
    }
    assert _after_generate(state) == "fail"  # type: ignore[arg-type]


def test_generate_normal_goes_to_validate() -> None:
    assert _after_generate({}) == "validate"


def test_retry_exhaustion_terminates() -> None:
    """预算耗尽由 selfheal 标 end_reason(计数=实际发起的重试次数),路由收束 fail。"""
    assert (
        _after_selfheal(
            {"execution": FAILED, "retry_count": MAX_RETRY, "end_reason": "retry_exhausted"}
        )
        == "fail"
    )


def test_retry_only_via_selfheal_counting() -> None:
    assert _after_selfheal({"execution": FAILED, "retry_count": 0}) == "retry"


# understand 复语直通条件边(与 generate→validate 同构)----


def test_understand_passthrough_short_circuit_goes_fail() -> None:
    """复语直通短路产物(end_reason=no_data)直达 fail 终态,不进 retrieve/generate。"""
    assert _after_understand({"end_reason": "no_data"}) == "fail"


def test_understand_normal_goes_to_route_intent() -> None:
    """数据查询路径节点序列:正常问句 understand→route_intent(检索前三态
    路由)→retrieve;路由失败在节点内回退,拓扑不因路由增分支。"""
    assert _after_understand({}) == "route_intent"


def test_understand_blocked_end_reason_also_fails() -> None:
    """条件边以 end_reason 存在与否收束(与 _after_generate 同构),不只认 no_data。"""
    assert _after_understand({"end_reason": "blocked"}) == "fail"

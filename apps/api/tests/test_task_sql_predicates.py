"""task 仓储 SQL 状态谓词与 models 集合常量的单一事实源守护。

SQL 文本不可参数化 IN 列表,谓词经 models.sql_in 从集合常量插值;
本测试双闸:(1) 源码级——三仓储禁再出现裸状态字面量(防新增谓词
绕开常量);(2) 语义级——sql_in 产物与集合定义互检(防插值函数漂移)。
"""

import re
from pathlib import Path

from kongming.task import models as m

_TASK_DIR = Path(__file__).resolve().parent.parent / "kongming" / "task"
_SQL_REPO_FILES = ("repository.py", "system_repo.py", "collab_repo.py")

# 全部合法状态值(任务 + 步骤)的裸字面量形态;命中即谓词绕开了常量单源
_BARE_STATUS = re.compile(
    r"'(PLANNING|RUNNING|AWAITING_APPROVAL|PAUSED|INTERRUPTED|DONE|FAILED|CANCELLED|PENDING|SKIPPED)'"
)


def test_repo_sql_has_no_bare_status_literals() -> None:
    violations: list[str] = []
    for name in _SQL_REPO_FILES:
        path = _TASK_DIR / name
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if _BARE_STATUS.search(line):
                violations.append(f"task/{name}:{i} 裸状态字面量: {line.strip()}")
    assert not violations, "SQL 状态谓词绕开 models 常量:\n" + "\n".join(violations)


def test_sql_in_reproduces_set_membership_exactly() -> None:
    for values in (m.STEP_TERMINAL, m.TASK_ACTIVE, m.STEP_OPEN, m.STEP_REQUEUE):
        rendered = m.sql_in(values)
        parsed = set(re.findall(r"'([A-Z_]+)'", rendered))
        assert parsed == set(values), f"sql_in 产物与集合不一致: {rendered} vs {values}"


def test_step_state_partition_complete() -> None:
    """开放态 ∪ 终态 = 全部步骤状态且不相交(取消收敛谓词的完备性前提)。"""
    all_states = set(m.STEP_TRANSITIONS)
    assert all_states == m.STEP_OPEN | m.STEP_TERMINAL
    assert not m.STEP_OPEN & m.STEP_TERMINAL
    assert m.STEP_REQUEUE <= m.STEP_OPEN

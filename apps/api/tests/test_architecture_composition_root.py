# pyright: reportPrivateUsage=false
"""组合根装配纪律:受管服务类仅限组合根构造(architecture test)。

后台派发曾绕过工厂裸构造 TaskService(缺 graph_repo),终态收口的图级
快照清理在 service_lifecycle 静默空转,快照无界滞留且与内部端点行为
分叉;本测试把「构造面唯一」固化为机检契约,防同类旁路复发。
"""

import ast
from pathlib import Path

_API_ROOT = Path(__file__).resolve().parent.parent / "kongming"

# 服务类名 → 允许出现的构造点(kongming/ 下相对路径);新受管服务类在此登记
_MANAGED_CONSTRUCTIONS: dict[str, set[str]] = {
    "TaskService": {"task/dependencies.py"},
}


def _iter_production_files() -> list[Path]:
    return sorted(_API_ROOT.rglob("*.py"))


def test_managed_services_only_constructed_in_composition_root() -> None:
    violations: list[str] = []
    for path in _iter_production_files():
        rel = path.relative_to(_API_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        violations.extend(
            f"{rel}:{node.lineno} 裸构造 {node.func.id}"
            for node in ast.walk(tree)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in _MANAGED_CONSTRUCTIONS
                and rel not in _MANAGED_CONSTRUCTIONS[node.func.id]
            )
        )
    assert not violations, "受管服务类绕过组合根构造:\n" + "\n".join(violations)

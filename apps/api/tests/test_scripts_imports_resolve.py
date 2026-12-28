"""scripts/ 运维脚本与 evals 工具的 kongming import 可解析性冒烟。

拆分类重构曾删除 documents_service 模块但漏改 scripts/ 消费方,回填脚本
一运行即 ModuleNotFoundError(ruff/import-linter 均不解析 scripts/)。
本测试 ast 提取两目录下对 kongming 的 import 并逐项解析,只验模块路径与
符号存在,不执行脚本主体。
"""

import ast
import importlib
from pathlib import Path

_API_ROOT = Path(__file__).resolve().parent.parent

# 覆盖面:运维脚本 + evals 独立工具(自带 sys.path hack 的生成器也在内)
_SCANNED_DIRS = (
    _API_ROOT / "scripts",
    _API_ROOT / "evals" / "retrieval",
)


def _kongming_imports(path: Path) -> list[tuple[str, list[str]]]:
    """返回 [(模块路径, [导入符号])],仅 kongming 顶包。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: list[tuple[str, list[str]]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.ImportFrom) and node.module):
            continue
        if node.module != "kongming" and not node.module.startswith("kongming."):
            continue
        names = [a.name for a in node.names if a.name != "*"]
        if names:
            out.append((node.module, names))
    return out


def test_scripts_and_evals_kongming_imports_resolve() -> None:
    targets = [p for d in _SCANNED_DIRS for p in sorted(d.glob("*.py")) if p.name != "__init__.py"]
    assert targets, "扫描目录为空,覆盖面失效"
    failures: list[str] = []
    for path in targets:
        for module, names in _kongming_imports(path):
            try:
                mod = importlib.import_module(module)
            except Exception as e:  # noqa: BLE001 — 任何导入失败都算断裂
                failures.append(
                    f"{path.relative_to(_API_ROOT)}: import {module} → {type(e).__name__}: {e}"
                )
                continue
            failures.extend(
                f"{path.relative_to(_API_ROOT)}: from {module} import {name} → 符号不存在"
                for name in names
                if not hasattr(mod, name)
            )
    assert not failures, "kongming import 断裂:\n" + "\n".join(failures)

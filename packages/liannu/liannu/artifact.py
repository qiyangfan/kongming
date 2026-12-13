"""一次 SQL 解析产物承载全部校验与改写结果,调用方复用同一产物,避免重复解析。

解析、判定与改写在原生核心(liannu._native,Rust)完成;本类型是 Python 门面,
公开 API 与字段与纯 Python 版逐字兼容,行为契约见 ADR-017。
"""

from typing import Any

from liannu.depth import DEFAULT_MAX_DEPTH
from liannu.native import parse_native
from liannu.verdict import Verdict


class GuardError(Exception):
    """改写操作遇上未通过解析门的产物(内置路径对应 ParseError 上抛形态)。"""


class GuardArtifact:
    """一次解析的全部产物;判定方法只读,不改写语句树(apply 除外,终态操作)。

    depth_exceeded/parse_error/depth_reason 等字段语义与纯 Python 版一致;
    引擎产物不再暴露 sqlglot 语句树,根语句访问走 validate_roots。
    """

    def __init__(
        self,
        sql: str,
        dialect: str,
        *,
        parse_error: str | None,
        depth_exceeded: bool,
        depth_reason: str | None,
        max_depth: int,
        native: Any,
    ) -> None:
        self.sql = sql
        self.dialect = dialect
        self.parse_error = parse_error
        self.depth_exceeded = depth_exceeded
        self.depth_reason = depth_reason
        self.max_depth = max_depth
        self._native = native

    @classmethod
    def parse(
        cls, sql: str, *, dialect: str = "postgres", max_depth: int = DEFAULT_MAX_DEPTH
    ) -> "GuardArtifact":
        """单遍解析入口:深度预扫描 → 原生解析一次 → AST 深度兜底。"""
        if dialect != "postgres":
            # 原生核心只承载 PG 方言:静默按 PG 处理比显式报错更危险(fail-closed)
            raise ValueError(f"liannu 仅支持 postgres 方言,收到 {dialect!r}")
        # 钳制到 i64 域:超大值等价「不设限」,负数交给原生按受控拒绝处理
        max_depth = max(min(max_depth, 2**63 - 1), -(2**63))
        art = parse_native(sql, dialect, max_depth)
        return cls(
            art.sql,
            art.dialect,
            parse_error=art.parse_error,
            depth_exceeded=art.depth_exceeded,
            depth_reason=art.depth_reason,
            max_depth=art.max_depth,
            native=art,
        )

    # ── 判定(复用同一产物)───────────────────────────────────

    def check_firewall(self) -> Verdict:
        """防火墙判定:只读根白名单 + SELECT INTO + 写/DDL 节点 + 危险函数。"""
        passed, reason = self._native.check_firewall()
        return Verdict(passed, reason)

    def check_schema_scope(self, allowed_schemas: set[str]) -> Verdict:
        """schema 白名单:显式限定引用仅允许落在 allowed_schemas 内。"""
        passed, reason = self._native.check_schema_scope(set(allowed_schemas))
        return Verdict(passed, reason)

    def check_reserved_tables(self) -> Verdict:
        """保留表拒读:保留前缀/名 + CTE 遮蔽防护 + 保留 schema。"""
        passed, reason = self._native.check_reserved_tables()
        return Verdict(passed, reason)

    # ── 根语句访问(validate 派生判定用;引擎产物不暴露 sqlglot AST)─────

    def validate_roots(self) -> tuple[int, str | None, bool | None]:
        """(语句数, 首语句根名, 首语句是否只读根);空产物后两项为 None。"""
        roots: tuple[int, str | None, bool | None] = self._native.validate_roots()
        return roots

    def statement_count(self) -> int:
        """语句数(空段不计,与内置「过滤 None 后计数」一致)。"""
        count: int = self._native.statement_count()
        return count

    # ── 行级改写结构(复用同一产物)─────────────────────────────

    def main_table_ref(self) -> tuple[str, str | None] | None:
        """最外层裸表引用;解析门未过/取不到均返 None(内置 extract 语义)。"""
        ref: tuple[str, str | None] | None = self._native.main_table_ref()
        return ref

    def apply_scope_filter(
        self, *, filter_type: str, column: str | None, values: list[object]
    ) -> tuple[str, dict[str, object]]:
        """谓词 AND 进最外层 WHERE;解析门未过时抛 GuardError(对应内置 ParseError 上抛)。"""
        try:
            sql, names = self._native.apply_scope_filter(filter_type, column, len(values))
        except ValueError as e:
            raise GuardError(str(e)) from None
        return sql, dict(zip(names, values, strict=False))

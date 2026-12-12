"""限制 SQL 解析的嵌套深度,避免深层表达式或子查询触发解析资源耗尽。
默认上限为 32;超限在解析前拒绝,扫描与解析均由原生核心完成。"""

from liannu.native import load_native

DEFAULT_MAX_DEPTH = 32


def max_paren_depth(sql: str) -> int:
    """轻量词法扫描:返回圆括号最大嵌套深度(不计引号内/注释内括号)。

    跳过单引号字符串('' 转义)、双引号标识符、PG Dollar 引用($tag$…$tag$)、
    行注释 --、块注释 /* */(PG 支持嵌套,计层配对)。
    """
    return int(load_native().max_paren_depth(sql))

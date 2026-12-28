"""SQL 自愈错误的分类与修正指令生成。

语义预检类别的修正指令单源在 sqlsemantic.category_guidance;本模块只做
「场景骨架句 + 单源指令」的模板组装,不写第二份类别文案。
"""

import re

from kongming_agent.sqlsemantic import (
    CATEGORY_BRIDGE_JOIN,
    CATEGORY_COLUMN,
    CATEGORY_TABLE,
    category_guidance,
)


def selfheal_guidance(error: str) -> str:
    """自愈喂回分类:按 PG 错误形态生成针对性修正指令。

    旧行为对一切 does-not-exist 附表哨兵出口——列不存在会被引向弃答
    (表存在,出口是改列);泛化「请修正」使机械错同因连败(
    missing FROM-clause 重试 2 轮同错)。纯函数,优先级自上而下:别名→
    列→关系;哨兵出口仅关系类(表/列以外的 does-not-exist 如函数/类型,
    维持泛化喂回,不误引弃答出口)。
    """
    low = error.lower()
    missing = re.search(r'missing from-clause entry for table "([^"]+)"', low)
    if missing:
        return (
            f"SQL 引用了「{missing.group(1)}」但 FROM/JOIN 中并没有定义这个别名——"
            "为其补充对应表的 JOIN,或改用 FROM/JOIN 中已有的别名；"
            "只引用『可用表结构』清单中存在的表。"
        )
    if "select distinct" in low and "order by" in low:
        # PG 硬约束:DISTINCT 下 ORDER BY 键必须已投影。追问轮最易踩
        # (沿用上轮排序语义 + 关联分类列触发去重)。实测两级演化:模型
        # 先裸同错,采纳子查询后又把外层 DISTINCT 排序键留下——抽象
        # 指令修不动,必须给逐字正确形态模板并明令外层去 DISTINCT。
        return (
            "SELECT DISTINCT 的 ORDER BY 表达式必须出现在投影内,二者不可共存——"
            "正确做法:把「取前 N + 排序」整体放进子查询(排序键在该子查询投影内),"
            "外层直接 JOIN 所需的分类/名称列并沿用子查询携带的排序键,"
            "不再使用 DISTINCT。逐字形态示例:"
            "SELECT x.name, d.name FROM (SELECT e.entity_id, e.name, e.score"
            " FROM source e ORDER BY e.score DESC, e.entity_id LIMIT 5) x"
            " JOIN link l ON l.entity_id = x.entity_id"
            " JOIN dimension d ON d.dim_id = l.dim_id"
            " ORDER BY x.score DESC, x.entity_id；"
            "若确需去重,只按已在投影中的列排序。"
        )
    if re.search(r'column "[^"]+" .*does not exist', low) or (
        low.startswith('column "') and "does not exist" in low
    ):
        return (
            "引用的列不在所引用表的『可用表结构』清单中——只使用清单内的列名"
            "并核对拼写；若该表确无支撑问句口径的列，不得用其他列近似顶替。"
        )
    if re.search(r'relation "[^"]+" .*does not exist', low) or (
        low.startswith('relation "') and "does not exist" in low
    ):
        return (
            "所引用的表或列不在『可用表结构』清单中——核对清单；"
            "若清单确无所需数据，只输出 NO_RELEVANT_TABLE。"
        )
    return _semantic_guidance(error)


def _semantic_guidance(error: str) -> str:
    """语义预检分类对应的修正指令(类别指令单源,骨架句留本侧)。"""
    if CATEGORY_COLUMN in error:
        return (
            "语义预检指出列不存在——"
            f"{category_guidance(CATEGORY_COLUMN)};问句里的业务称谓不等于列名,"
            "不得臆造表中没有的字段;若没有对应列,按主键/编号分组与排序,"
            "或省略该名称列。"
        )
    if CATEGORY_TABLE in error:
        return f"语义预检指出表不存在——{category_guidance(CATEGORY_TABLE)};不得臆造表名。"
    if CATEGORY_BRIDGE_JOIN in error:
        return f"语义预检指出内连接桥接会丢基表行——{category_guidance(CATEGORY_BRIDGE_JOIN)}"
    return ""

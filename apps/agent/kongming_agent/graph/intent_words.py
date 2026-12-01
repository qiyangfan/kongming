"""意图分流的规则词表与判定(纯函数;LLM 路由缺席时的回退单源)。"""

# 知识型意图词表(规则初判;误分流只影响答法无数据副作用,spec)
KNOWLEDGE_INTENT_WORDS = (
    "是什么",
    "为什么",
    "政策",
    "流程",
    "口径",
    "定义",
    "规范",
    "制度",
    "办法",
    "怎么规定",
    "区别",
    "机制",
    "原理",
    "取值",
)

# 强文档意图词表——「是什么」是泛系系词,数据追问(「这些影片各自的
# 分类是什么」)与文档问句同形;多轮会话在场时仅系词命中不分流(结构性
# 条件替代指代词表,弱信号词表曾两次误伤的教训)
DOC_STRONG_INTENT_WORDS = tuple(w for w in KNOWLEDGE_INTENT_WORDS if w != "是什么")

# SQL 强意图词表用于识别明显的数据库查询请求，只收**几乎只在
# 问库出现**的通用强信号;通用量词(多少/数量/平均/最高/哪个)不收。
# 库名/表名/字段名不得作为意图信号:租户数据不可预设,意图由模型判定,
# 词表只保留与数据源无关的 SQL 语义词。
SQL_INTENT_WORDS = (
    "数据",
    "数据库",
    "表里",
    "表中",
    "库中",
    "统计",
    "查询",
    "列出",
    "显示",
    "排名",
    "SQL",
    "sql",
)

# 文档/表格线索:数据意图的 SQL 生成器返回 NO_RELEVANT_TABLE 时,若检索
# 已有文档命中且问句带这些线索,允许回退文档回答;只在哨兵失败后生效。
DOCUMENT_TABLE_CUES = (
    "文档",
    "附件",
    "PDF",
    "pdf",
    "扫描",
    "表格",
    "表中",
    "表里",
    "截图",
    "图片",
)


def is_document_table_question(question: str) -> bool:
    """问句是否带文档/表格线索(用于 NO_DATA 后的文档回退)。"""
    return any(cue in question for cue in DOCUMENT_TABLE_CUES)


def is_knowledge_intent(question: str) -> bool:
    """知识型意图规则判定(纯函数)。"""
    return any(w in question for w in KNOWLEDGE_INTENT_WORDS)


def is_strong_doc_intent(question: str) -> bool:
    """强文档意图判定(纯函数)——泛系系词之外的显式文档词。"""
    return any(w in question for w in DOC_STRONG_INTENT_WORDS)


def is_sql_intent(question: str) -> bool:
    """判断问题是否包含明确的数据库查询意图。"""
    return any(w in question for w in SQL_INTENT_WORDS)

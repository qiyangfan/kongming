"""实体角色白名单与桥接键具体性约束(纯函数、零 IO)。

独立成模块是为了让仓储层能直接引用角色常量与桥接判定,而不必 import 带出站与
用量上报依赖的抽取器——import-linter 契约要求 repository 层不得反向 import
service/router 层,而抽取器会经 llmusage/control 传递到 service。
"""

import re

ENTITY_ROLES = (
    "OPERATOR",
    "REGISTRATION",
    "MODEL",
    "PRODUCT",
    "CONTRACT_ID",
    "LOCATION",
    "PERSON",
    "ORG",
    "EVENT",
    "OTHER",
)
# 种子锚点角色:能标识“主体/对象”的可桥接实体;地点/事件/泛词只落库,不作种子。
# ORG 保留给“运营商被抽成组织”的形态,由跨文档 df 上限过滤 faa/ntsb 等泛组织。
ANCHOR_ROLES = ("OPERATOR", "REGISTRATION", "MODEL", "PRODUCT", "CONTRACT_ID", "ORG")
_ROLE_SET = frozenset(ENTITY_ROLES)

# 桥接键具体性约束:抽取器会把日期、法规/标准编号、附件与条款编号、治理机构、
# 角色词、市场基础设施与监管机构、无品牌前缀的类别泛称也标成锚点角色。用它们
# 桥接等于把「同一天 / 同一条法规 / 同一类机构」的无关文档连起来,必须在选种子
# 实体时剔除(索引仍保留全量实体,只约束谁能当桥)。
_ANCHOR_JUNK: tuple[re.Pattern[str], ...] = (
    # 日期(整名就是日期)
    re.compile(
        r"^(?:(?:january|february|march|april|may|june|july|august|september|october|"
        r"november|december)\s+\d{1,2},?\s+\d{4}|\d{4}[-/]\d{1,2}[-/]\d{1,2}|"
        r"\d{1,2}/\d{1,2}/\d{2,4}|\d{4}年\d{1,2}月(?:\d{1,2}日)?)$",
        re.I,
    ),
    # 法规/标准编号
    re.compile(r"^(?:en|iec|iso|ul|cei|gb|bs|vde|cfr)\s*-?\s*\d|\bcfr\b", re.I),
    # 结构引用(条款/附件/表单编号)
    re.compile(
        r"^(?:rule|section|item|form|exhibit|schedule|appendix|part|article|note|table|"
        r"figure|chapter|clause|annex|addendum|page|paragraph)\b",
        re.I,
    ),
    re.compile(r"\bexhibits?\b", re.I),
    # 治理机构与角色词
    re.compile(r"(?:委员会|董事会|监事会|独立董事)$"),
    re.compile(
        r"^(?:实际控制人|控股股东|标的公司|子公司|分公司|关联方|一致行动人|投资者|"
        r"债权人|管理人|公司及子公司|有限公司|股份有限公司|有限责任公司|发行人|"
        r"上市公司|本公司|本集团|集团|the company|company|companies|board|committee|"
        r"group|notes|shares|stock)$",
        re.I,
    ),
    # 市场基础设施与监管机构
    re.compile(
        r"(?:证券交易所|登记结算|中登|中国结算|中央结算|清算所|股转系统|证监会|证监局|"
        r"人民银行|金融监管|国资委|发改委|财政部|securities and exchange commission)"
    ),
    # 只有类别没有品牌前缀的泛称
    re.compile(
        r"^(?:信托|基金|证券|银行|保险|期货|资产管理|投资管理|融资租赁|律师|会计师|"
        r"审计|评估|理财)(?:公司|事务所|有限|股份|有限责任公司)?$"
    ),
    # 规格/版本/编号类
    re.compile(r"^ip\s?\d{2}$", re.I),
    # 版本号必须带 v 前缀:否则会误杀机型(737-800)与合同号(2024-001)
    re.compile(r"^v\d+(?:[.\s]\d+)+$", re.I),
    re.compile(
        r"^\d+(?:\.\d+)?\s*(?:kw|w|v|a|ah|kwh|mw|kva|hz|mm|cm|m|kg|元|股|万股|亿元|万元|%)$",
        re.I,
    ),
    # 只拒 4 位以内的裸数字(年份/计数);更长的数字串是注册号/牌照号,必须放行
    re.compile(r"^\d{1,4}$"),
)


def is_bridgeable_anchor(name: str) -> bool:
    """锚点名是否够具体、可以当跨文档桥接键。

    索引里保留全量实体;本判定只在选种子实体时生效,避免用日期、法规编号、
    附件号、治理机构、角色词、监管与市场基础设施、类别泛称做桥接。
    """
    text = name.strip()
    # 两字中文机构名(华为/腾讯)必须放行;单字几乎必是噪声
    if len(text) < 2:
        return False
    return not any(pattern.search(text) for pattern in _ANCHOR_JUNK)


# 锚点角色权重(邻居排序用):三处 SQL 的 CASE 由同一张表生成,避免各写一遍
ROLE_WEIGHTS: dict[str, int] = {
    "OPERATOR": 4,
    "REGISTRATION": 4,
    "ORG": 3,
    "CONTRACT_ID": 3,
    "MODEL": 2,
    "PRODUCT": 2,
}


def role_weight_case(column: str = "e.role", *, default: int = 1) -> str:
    """生成 SQL CASE 表达式(权重表单源);column 由调用方给定,值来自白名单常量。"""
    arms = " ".join(f"WHEN '{role}' THEN {weight}" for role, weight in ROLE_WEIGHTS.items())
    return f"CASE {column} {arms} ELSE {default} END"


def normalize_entity_role(role: object) -> str:
    """实体角色收敛到白名单;未知/缺失一律 OTHER(纯函数)。"""
    value = str(role or "").strip().upper()
    return value if value in _ROLE_SET else "OTHER"

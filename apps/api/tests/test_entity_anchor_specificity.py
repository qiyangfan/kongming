"""锚点具体性约束:哪些实体名可以当跨文档桥接键。"""

import pytest

from kongming.rag.entity_extract import is_bridgeable_anchor


@pytest.mark.parametrize(
    "name",
    [
        # 日期(索引里是规范化后的形态)
        "june 26 2026",
        "2026-12-05",
        "2026年12月5日",
        # 法规/标准编号
        "17 cfr 240 14a 12",
        "iec 61000 6 1",
        "en50549 1",
        # 结构引用
        "exhibit 10 1",
        "rule 14a 12",
        "section 12 b",
        "item 9 01",
        # 治理机构与角色词
        "提名委员会",
        "董事会战略与可持续发展委员会",
        "实际控制人",
        "标的公司",
        "the company",
        # 市场基础设施与监管机构
        "深圳证券交易所",
        "中国证券登记结算有限责任公司",
        "中登公司",
        "securities and exchange commission",
        # 无品牌前缀的类别泛称
        "信托公司",
        "律师事务所",
        "理财公司",
        # 规格/版本/裸数字
        "ip66",
        "ip 66",
        "v1 2",
        "30kw",
        "2024",
        # 结构引用与角色词(补全后的形态)
        "note 12",
        "table 3",
        "chapter 5",
        "有限公司",
        "发行人",
        "本集团",
    ],
)
def test_junk_anchors_rejected(name: str) -> None:
    assert is_bridgeable_anchor(name) is False


@pytest.mark.parametrize(
    "name",
    [
        "acme air",
        "n98763",
        "t6 g3",
        "ddsu666",
        "pricewaterhousecoopers llp",
        "大信会计师事务所",
        "金通灵公司",
        "中粮集团有限公司",
        "武汉大学",
        "ht 2024 001",
        "5 000 senior notes due 2028",
        # 机型/合同号/注册号:数字串不得被当成噪声
        "737-800",
        "2024-001",
        "110105005196323",
    ],
)
def test_specific_anchors_accepted(name: str) -> None:
    assert is_bridgeable_anchor(name) is True


def test_single_char_rejected() -> None:
    """单字几乎必是噪声;两字中文机构名(华为/腾讯)必须放行。"""
    assert is_bridgeable_anchor("x") is False
    assert is_bridgeable_anchor("华为") is True

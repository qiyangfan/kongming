"""验证引用键、两级内容净化、降级处理和 sources 投影。"""

from typing import ClassVar

import pytest

from kongming_agent.graph.citations import (
    build_citation_aliases,
    is_citation_key_shape,
    sanitize_citations,
    strip_negative_citations,
    surviving_markers,
)


class TestShape:
    """键形态判定(非键形态不被剥离)。"""

    @pytest.mark.parametrize("token", ["员工手册-A7F2", "a-B3F2", "手册-A7F2"])
    def test_key_shapes(self, token: str) -> None:
        assert is_citation_key_shape(token) is True

    @pytest.mark.parametrize("token", ["普通文本", "3 库存政策", "abc-xyz", "A7F2"])
    def test_non_key_shapes(self, token: str) -> None:
        assert is_citation_key_shape(token) is False


class TestNegativeSentences:
    """负向断言句不标来源;正向句引用保留(防「未提及」与引用矛盾)。"""

    LEGAL: ClassVar[list[str]] = ["员工手册-A7F2"]

    def test_pure_negative_sentence_drops_citation(self) -> None:
        r = sanitize_citations("文档中未提及相关内容【员工手册-A7F2】。", self.LEGAL)
        text, dropped = strip_negative_citations(r.text, r.surviving_keys)
        assert dropped == 1
        assert text == "文档中未提及相关内容。"
        assert surviving_markers(text) == []

    def test_positive_sentence_keeps_citation(self) -> None:
        src = "文档中未提及退货期【员工手册-A7F2】。生鲜商品不支持退货【员工手册-A7F2】。"
        r = sanitize_citations(src, self.LEGAL)
        text, dropped = strip_negative_citations(r.text, r.surviving_keys)
        assert dropped == 1
        assert text.count("【员工手册-A7F2】") == 1
        assert surviving_markers(text) == ["员工手册-A7F2"]

    def test_mixed_clause_keeps_positive_citation(self) -> None:
        """同一句内「未提及 X,但 Y 仍可」的引用属于正向分句,不得误删。"""
        src = "文档未提及退款期【员工手册-A7F2】,但生鲜商品不支持退货【员工手册-A7F2】。"
        r = sanitize_citations(src, self.LEGAL)
        text, dropped = strip_negative_citations(r.text, r.surviving_keys)
        assert dropped == 1
        assert text.count("【员工手册-A7F2】") == 1
        assert surviving_markers(text) == ["员工手册-A7F2"]

    def test_non_key_brackets_untouched(self) -> None:
        text, dropped = strip_negative_citations("文档未提及【备注】。", self.LEGAL)
        assert text == "文档未提及【备注】。"
        assert dropped == 0


class TestSanitize:
    """两级匹配(全等保留/后缀命中保留/皆不命中降级)。"""

    LEGAL: ClassVar[list[str]] = ["员工手册-A7F2", "运维手册-9F2E"]

    def test_exact_match_kept(self) -> None:
        r = sanitize_citations("答案一句【员工手册-A7F2】。", self.LEGAL)
        assert r.text == "答案一句【员工手册-A7F2】。"
        assert r.stripped == 0
        assert r.surviving_keys == ("员工手册-A7F2",)

    def test_suffix_match_canonicalized(self) -> None:
        """模型改写人读前缀(手册-A7F2),末段哈希后缀合法 → 归一为权威键
        (chat spec:正文与 sources 双向无幽灵——surviving 必须是合法键,
        doc_answer 的 by_key 精取才能命中,否则正文有标注而列表无条目)。"""
        r = sanitize_citations("答案一句【手册-A7F2】。", self.LEGAL)
        assert r.text == "答案一句【员工手册-A7F2】。"
        assert r.stripped == 0
        assert r.surviving_keys == ("员工手册-A7F2",)

    def test_bare_hash_suffix_normalized_to_legal_key(self) -> None:
        """模型只写 4 位后缀时,唯一命中合法键应归一,不能留下无来源标记。"""
        r = sanitize_citations("答案一句【A7F2】。", self.LEGAL)
        assert r.text == "答案一句【员工手册-A7F2】。"
        assert r.surviving_keys == ("员工手册-A7F2",)
        assert r.stripped == 0

    def test_no_ghost_between_text_and_surviving(self) -> None:
        """不变式:正文中每个键形态标记都必须是 surviving 中的合法键
        (投影单一来源——doc_answer 的 sources 由 surviving_keys 派生)。"""
        src = "全等【员工手册-A7F2】;改写【手册-A7F2】;编造【假键-0BAD】;普通【备注】。"
        r = sanitize_citations(src, self.LEGAL)
        assert r.surviving_keys == ("员工手册-A7F2",)
        for token in surviving_markers(r.text):
            if is_citation_key_shape(token):
                assert token in self.LEGAL, f"正文残留非权威键 {token}(幽灵条目)"

    def test_no_match_downgraded(self) -> None:
        """编造键降级为纯文本:剥括号、保留括号内文字、句子其余部分逐字不变。"""
        src = "依据【HR制度-DEAD】执行。"
        r = sanitize_citations(src, self.LEGAL)
        assert r.text == "依据HR制度-DEAD执行。"
        assert r.stripped == 1
        assert r.surviving_keys == ()

    def test_mixed(self) -> None:
        src = "一【员工手册-A7F2】二【手册-A7F2】三【假键-0BAD】四"
        r = sanitize_citations(src, self.LEGAL)
        # 二处后缀命中归一为权威键(修订:正文与 sources 双向无幽灵)
        assert r.text == "一【员工手册-A7F2】二【员工手册-A7F2】三假键-0BAD四"
        assert r.stripped == 1
        # 全等与后缀命中同归一 → 去重为单一权威键(同一文档一项来源,不重复)
        assert r.surviving_keys == ("员工手册-A7F2",)

    def test_empty_legal_skips_all(self) -> None:
        """合法键为空整体跳过(零标记误伤)。"""
        src = "任何【员工手册-A7F2】都原样"
        r = sanitize_citations(src, [])
        assert r.text == src
        assert r.stripped == 0

    def test_plain_brackets_kept(self) -> None:
        """普通中括号文本(非键形态)不被降级( 第二条)。"""
        src = "价格【含税】与否【待确认】"
        r = sanitize_citations(src, self.LEGAL)
        assert r.text == src
        assert r.stripped == 0

    def test_doc_and_section_title_alias_normalized(self) -> None:
        """模型用文档名/章节标题代替引用键时,归一到对应父块键,避免无来源标记。"""
        hints = [
            {
                "citation_key": "员工手册-A7F2",
                "source_ref": "员工手册.md §2仓储与保管",
                "content": "# 仓储与保管\n正文",
            }
        ]
        aliases = build_citation_aliases(hints)
        assert aliases["仓储与保管"] == "员工手册-A7F2"
        assert aliases["员工手册"] == "员工手册-A7F2"
        for src in ("答案【仓储与保管】。", "答案【# 仓储与保管】。", "答案【员工手册】。"):
            r = sanitize_citations(src, self.LEGAL, aliases)
            assert r.text == "答案【员工手册-A7F2】。"
            assert r.surviving_keys == ("员工手册-A7F2",)
            assert r.stripped == 0

    def test_alias_does_not_swallow_plain_brackets(self) -> None:
        """无别名命中的普通括号仍原样保留。"""
        hints = [{"citation_key": "员工手册-A7F2", "source_ref": "员工手册.md §2仓储"}]
        r = sanitize_citations("价格【含税】", self.LEGAL, build_citation_aliases(hints))
        assert r.text == "价格【含税】"
        assert r.surviving_keys == ()

    def test_duplicate_section_title_not_aliased(self) -> None:
        """同名章节出现在多个父块时不猜来源,避免标错文档。"""
        hints = [
            {"citation_key": "员工手册-A7F2", "source_ref": "员工手册.md §2租赁与逾期"},
            {"citation_key": "运维手册-9F2E", "source_ref": "运维手册.md §2租赁与逾期"},
        ]
        aliases = build_citation_aliases(hints)
        assert "租赁与逾期" not in aliases
        assert aliases["员工手册"] == "员工手册-A7F2"

    def test_non_markdown_document_name_strips_extension(self) -> None:
        """PDF/DOCX/TXT 文档名也要能按去扩展名的标题别名归一。"""
        for doc_name, key in (
            ("设备手册.pdf", "设备手册-A7F2"),
            ("设备手册.docx", "设备手册-B8E1"),
            ("设备手册.txt", "设备手册-C9D0"),
        ):
            hints = [{"citation_key": key, "source_ref": f"{doc_name} §1押金"}]
            aliases = build_citation_aliases(hints)
            assert aliases["设备手册"] == key
            r = sanitize_citations("答案【设备手册】。", [key], aliases)
            assert r.text == f"答案【{key}】。"
            assert r.surviving_keys == (key,)

    def test_empty_text(self) -> None:
        r = sanitize_citations("", self.LEGAL)
        assert r.text == "" and r.stripped == 0


class TestSurvivingProjection:
    """sources 投影与正文存活标记一一对应(不重不漏)。"""

    def test_projection_matches_surviving(self) -> None:
        src = "一【员工手册-A7F2】二【员工手册-A7F2】三【运维手册-9F2E】"
        r = sanitize_citations(src, ["员工手册-A7F2", "运维手册-9F2E"])
        assert list(r.surviving_keys) == surviving_markers(r.text)
        # 去重:同一键多处标注只一项(不重);无幽灵(不漏)
        assert r.surviving_keys == ("员工手册-A7F2", "运维手册-9F2E")

    def test_downgraded_not_in_projection(self) -> None:
        src = "真【员工手册-A7F2】假【假键-0BAD】"
        r = sanitize_citations(src, ["员工手册-A7F2"])
        # 存活键只含真引用;编造键被剥括号降级(文字保留但非标记)
        assert r.surviving_keys == ("员工手册-A7F2",)
        assert r.text == "真【员工手册-A7F2】假假键-0BAD"
        assert "假键-0BAD" not in r.surviving_keys
        assert "假键-0BAD" not in surviving_markers(r.text)


class TestDocLevelAliases:
    """模型把文档名/标题当引用键时,归一到该文档首个父块键。"""

    HINTS: ClassVar[list[dict[str, str]]] = [
        {
            "citation_key": "DCA19CA169-707A",
            "source_ref": "DCA19CA169.md §1DCA19CA169 — UNITED AIR LINES INC",
            "content": "# DCA19CA169 — UNITED AIR LINES INC\nPage 1",
        },
        {
            "citation_key": "DCA19CA169-B0C6",
            "source_ref": "DCA19CA169.md §4DCA19CA169 — UNITED AIR LINES INC",
            "content": "Owner/Operator Information",
        },
    ]
    LEGAL: ClassVar[list[str]] = ["DCA19CA169-707A", "DCA19CA169-B0C6"]

    def test_doc_title_with_section_suffix_normalized(self) -> None:
        aliases = build_citation_aliases(self.HINTS)
        r = sanitize_citations("事故【DCA19CA169 — UNITED】。", self.LEGAL, aliases)
        assert r.text == "事故【DCA19CA169-707A】。"
        assert r.surviving_keys == ("DCA19CA169-707A",)

    def test_doc_name_section_token_normalized(self) -> None:
        aliases = build_citation_aliases(self.HINTS)
        doc_ref = "DCA19CA169.md §1DCA19CA169 — UNITED"
        r = sanitize_citations(f"事故【{doc_ref}】。", self.LEGAL, aliases)
        assert r.surviving_keys == ("DCA19CA169-707A",)

    def test_operator_text_not_mapped(self) -> None:
        """纯运营商文本不是引用键,不应被映射成来源。"""
        aliases = build_citation_aliases(self.HINTS)
        r = sanitize_citations("运营商【UNITED AIR LINES INC】。", self.LEGAL, aliases)
        assert r.surviving_keys == ()
        assert r.text == "运营商【UNITED AIR LINES INC】。"


class TestCitationDefectRegressions:
    """评审发现的缺陷回归:分句边界、跨文档别名歧义、内容级负向词、短别名吞文本。"""

    def test_fullwidth_exclamation_splits_clause(self) -> None:
        """全角！？也是分句边界:同句后半的正向引用必须保留。"""
        text, dropped = strip_negative_citations(
            "未提及A【K-AAAA】！但B成立【K-AAAA】！", ["K-AAAA"]
        )
        assert dropped == 1
        assert text == "未提及A！但B成立【K-AAAA】！"

    def test_cross_document_same_alias_not_built(self) -> None:
        """清洗会剥掉前导数字:不同年份的同名文档不得并成同一个别名。"""
        hints = [
            {
                "citation_key": "2023年度报告-1111",
                "source_ref": "2023年度报告.pdf §1经营",
                "content": "正文",
            },
            {
                "citation_key": "2024年度报告-2222",
                "source_ref": "2024年度报告.pdf §1经营",
                "content": "正文",
            },
        ]
        aliases = build_citation_aliases(hints)
        assert "年度报告" not in aliases
        legal = ["2023年度报告-1111", "2024年度报告-2222"]
        r = sanitize_citations("见【2024年度报告】。", legal, aliases)
        assert r.surviving_keys == ()
        assert r.text == "见【2024年度报告】。"

    def test_same_document_multi_parent_alias_kept(self) -> None:
        """同一文档多父块仍建文档级别名(取首个命中键)。"""
        hints = [
            {"citation_key": "手册-1111", "source_ref": "员工手册.md §1总则", "content": "正文"},
            {"citation_key": "手册-2222", "source_ref": "员工手册.md §2细则", "content": "正文"},
        ]
        aliases = build_citation_aliases(hints)
        assert aliases["员工手册"] == "手册-1111"

    def test_content_level_negative_keeps_documented_exclusion(self) -> None:
        """「未包含在保修范围内」是文档写明的排除性事实,引用必须保留。"""
        text, dropped = strip_negative_citations(
            "以下情形未包含在保修范围内：人为损坏【K-AAAA】。", ["K-AAAA"]
        )
        assert dropped == 0
        assert "【K-AAAA】" in text

    def test_content_level_negative_with_doc_subject_strips(self) -> None:
        """主语是文档本身的缺失断言仍按无支撑处理。"""
        _text, dropped = strip_negative_citations("文档未包含违约责任【K-AAAA】。", ["K-AAAA"])
        assert dropped == 1

    def test_absence_assertion_with_doc_subject_strips(self) -> None:
        _text, dropped = strip_negative_citations(
            "所有文档未出现与机票兑换相关的描述【K-AAAA】。", ["K-AAAA"]
        )
        assert dropped == 1

    def test_short_alias_does_not_swallow_plain_text(self) -> None:
        """短别名(单字母/两字泛称)不得把普通方括号文本改写成引用。"""
        r = sanitize_citations("选项【A】正确。", ["A-1111"], {"A": "A-1111", "概述": "A-1111"})
        assert r.surviving_keys == ()
        assert r.text == "选项【A】正确。"


class TestSourceSubjectRegressions:
    """标题主体解析:只认破折号,避免年份区间/连字符标题造成同主体误判。"""

    def test_year_range_not_treated_as_subject(self) -> None:
        from kongming_agent.graph.doc_subject import same_subject_docs, source_subject

        assert source_subject("报告.pdf §1 2019–2021 年度经营情况") == ""
        assert (
            same_subject_docs(
                [
                    {"source_ref": "报告2023.pdf §1 2019–2021 年度经营情况"},
                    {"source_ref": "报告2024.pdf §1 2020–2021 年度经营情况"},
                ]
            )
            == []
        )

    def test_hyphen_title_not_treated_as_subject(self) -> None:
        from kongming_agent.graph.doc_subject import source_subject

        assert source_subject("手册.md §2 附录 - 修订记录") == ""

    def test_em_dash_subject_still_works(self) -> None:
        from kongming_agent.graph.doc_subject import same_subject_docs, source_subject

        assert source_subject("DCA19CA169.md §4DCA19CA169 — UNITED AIR LINES INC") == (
            "UNITED AIR LINES INC"
        )
        assert same_subject_docs(
            [
                {"source_ref": "A.md §1A-1 — ACME AIR"},
                {"source_ref": "B.md §2B-1 — ACME AIR"},
            ]
        ) == ["A.md", "B.md"]

    def test_numeric_tail_rejected(self) -> None:
        from kongming_agent.graph.doc_subject import source_subject

        assert source_subject("报告.pdf §1 RPT-1 — 2024 年度") == ""


class TestNoTextRewriteRegressions:
    """净化只删标记,不改写正文:不含负向断言的分句逐字原样返回。"""

    def test_positive_sentence_punctuation_kept(self) -> None:
        """句末标注不得被挪到句读前(挪位会改写终稿标点)。"""
        text, dropped = strip_negative_citations("2024年共发生3起事故。【K-AAAA】", ["K-AAAA"])
        assert dropped == 0
        assert text == "2024年共发生3起事故。【K-AAAA】"

    def test_non_citation_brackets_after_punctuation_kept(self) -> None:
        """非引用括号文本同样不参与挪位。"""
        text, dropped = strip_negative_citations("见附录A。【注意】", ["K-AAAA"])
        assert dropped == 0
        assert text == "见附录A。【注意】"

    def test_trailing_mark_in_negative_sentence_still_dropped(self) -> None:
        """句末标注仍随前一分句判定:负向句的句末引用照旧剥离。"""
        text, dropped = strip_negative_citations("文档未提及该型号。【K-AAAA】", ["K-AAAA"])
        assert dropped == 1
        assert text == "文档未提及该型号。"

    def test_mark_after_comma_in_negative_sentence_dropped(self) -> None:
        """逗号后的标注同属前一分句,负向判定不漏。"""
        text, dropped = strip_negative_citations(
            "文档未提及该型号，【K-AAAA】但退货期可查。", ["K-AAAA"]
        )
        assert dropped == 1
        assert text == "文档未提及该型号，但退货期可查。"


class TestNumericAliasFallback:
    """数字别名兜底只认完整名字:前缀命中会把引用标到错误文档。"""

    HINTS: ClassVar[list[dict[str, str]]] = [
        {
            "citation_key": "Q3报告-1111",
            "source_ref": "Q3报告.md §1经营",
            "content": "正文",
        }
    ]
    LEGAL: ClassVar[list[str]] = ["Q3报告-1111"]

    def test_prefix_of_alias_not_normalized(self) -> None:
        """未命中的「Q3报告补充说明」不得归一到「Q3报告」。"""
        aliases = build_citation_aliases(self.HINTS)
        r = sanitize_citations("结论见【Q3报告补充说明】。", self.LEGAL, aliases)
        assert r.surviving_keys == ()
        assert r.text == "结论见【Q3报告补充说明】。"

    def test_full_name_with_extension_still_normalized(self) -> None:
        """带扩展名的完整文档名仍可归一(分隔符收尾)。"""
        aliases = build_citation_aliases(self.HINTS)
        r = sanitize_citations("结论见【Q3报告.md】。", self.LEGAL, aliases)
        assert r.surviving_keys == ("Q3报告-1111",)


class TestBusinessIdNotStripped:
    """全数字尾段且前缀不是已知文档名:业务编号原样保留,不计入剥离数。"""

    LEGAL: ClassVar[list[str]] = ["员工手册-A7F2"]

    def test_business_serial_kept(self) -> None:
        r = sanitize_citations("订单【ORD-20260101】已发货。", self.LEGAL)
        assert r.text == "订单【ORD-20260101】已发货。"
        assert r.stripped == 0
        assert r.surviving_keys == ()

    def test_all_digit_key_with_known_prefix_still_stripped(self) -> None:
        """前缀是已知文档名的全数字键仍按非法键降级(编造引用不放行)。"""
        hints = [
            {
                "citation_key": "员工手册-A7F2",
                "source_ref": "员工手册.md §1总则",
                "content": "正文",
            }
        ]
        r = sanitize_citations(
            "见【员工手册-12345678】。", self.LEGAL, build_citation_aliases(hints)
        )
        assert r.stripped == 1
        assert "【" not in r.text

    def test_all_digit_legal_key_suffix_still_normalized(self) -> None:
        """合法键尾段全为数字时,改写前缀仍按后缀归一(不因业务编号规则丢匹配)。"""
        legal = ["员工手册-12345678"]
        r = sanitize_citations("见【手册-12345678】。", legal)
        assert r.surviving_keys == ("员工手册-12345678",)
        assert r.text == "见【员工手册-12345678】。"

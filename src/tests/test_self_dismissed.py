"""源头过滤：识别「模型自述无问题、却仍标不通过」的矛盾条目。

覆盖 aNo4 类典型样本——页眉编号一致、页脚页码连续、明确写「无格式错误」，
却仍以「不通过」出现在缺陷清单里。
"""

from graphs.nodes.format_audit_node import (
    _drop_self_dismissed_items,
    _is_self_dismissed_summary,
)


def _item(a_no: int, summary: str, match: str = "不通过", field: str = "页眉") -> dict:
    return {
        "aNo": a_no,
        "field": field,
        "type": "其他",
        "match": match,
        "summary": summary,
    }


class TestSelfDismissedSummary:
    def test_affirmative_only_summary_is_dismissed(self) -> None:
        """通篇肯定结论（与其他页一致 + 无格式错误）→ 属过程记录，不构成缺陷"""
        summary = (
            "第239、240、241页页眉的报告编号为BA001JD04260110，与其他页一致，"
            "但对应页脚页码分别为235、236、237，无格式错误"
        )
        assert _is_self_dismissed_summary(summary) is True

    def test_consistent_without_issue_word_is_dismissed(self) -> None:
        assert _is_self_dismissed_summary("经逐页核验，页眉页脚格式统一，无格式错误") is True

    def test_negative_claim_keeps_item(self) -> None:
        """摘要含真实缺陷表述时必须保留，不能被肯定词掩盖"""
        assert _is_self_dismissed_summary("第5页报告编号与其他页不一致，应为BA001JD04260110") is False

    def test_typo_item_keeps(self) -> None:
        assert _is_self_dismissed_summary("第151页序号145的裂缝长度误写为360m，应为360mm") is False

    def test_mixed_summary_keeps(self) -> None:
        """前半句肯定、后半句有缺陷 → 保留，避免误删真问题"""
        assert _is_self_dismissed_summary("封面日期与报告日期一致，但签字栏缺失") is False

    def test_existing_keywords_still_work(self) -> None:
        assert _is_self_dismissed_summary("属表格抽取伪影，符合规则无需处置") is True

    def test_empty_summary_keeps(self) -> None:
        assert _is_self_dismissed_summary("") is False


class TestDropSelfDismissedItems:
    def test_ano4_like_item_dropped(self) -> None:
        items = [
            _item(
                4,
                "第239、240、241页页眉的报告编号为BA001JD04260110，与其他页一致，"
                "但对应页脚页码分别为235、236、237，无格式错误",
            ),
            _item(5, "第203页页眉将「报告编号」误写为「报告编号」", field="页眉"),
        ]
        out = _drop_self_dismissed_items(items)
        assert len(out) == 2 - 1
        assert out[0]["aNo"] == 5

    def test_passed_item_untouched(self) -> None:
        """match=通过 的条目本就不进缺陷清单，过滤不得改变其结果"""
        items = [_item(1, "与其他页一致，无格式错误", match="通过")]
        assert len(_drop_self_dismissed_items(items)) == 1

    def test_real_defect_kept(self) -> None:
        items = [_item(2, "第30页页脚缺失，未标注页码", field="页脚")]
        out = _drop_self_dismissed_items(items)
        assert len(out) == 1

    def test_non_dict_items_passthrough(self) -> None:
        assert _drop_self_dismissed_items(["raw"]) == ["raw"]

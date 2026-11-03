"""跨页续表编号连续性误报治理

线上反馈：病害情况调查表跨页续排，序号只出现在续页首行/上一页末行，
模型按「本页序号不连续」判「缺失编号5、6」，属正常排版被判不通过。
"""

from typing import Any, Dict, List

from graphs.nodes._number_claim_guard import (
    SEQUENCE_VERIFIED_KEY,
    _sequence_row_present,
    guard_number_claims,
)

CROSS_PAGE_TEXT: str = """【第11页】
病害情况调查表
序号   部位        描述
4      桥面        网裂
【第12页】
5      支座        轻微锈蚀（内容跨页续排）
6      伸缩缝      杂物堵塞
【第20页】
（续表，本页无序号列）
"""


def _item(summary: str, field: str = "病害情况调查表-序号", type_name: str = "编号不一致") -> Dict[str, Any]:
    return {"field": field, "type": type_name, "match": "不通过", "summary": summary}


def test_sequence_row_present_detects_numbered_row() -> None:
    assert _sequence_row_present(CROSS_PAGE_TEXT, 5) is True
    assert _sequence_row_present(CROSS_PAGE_TEXT, 9) is False


def test_cross_page_hint_item_dropped() -> None:
    items: List[Dict[str, Any]] = [
        _item("第11页病害表缺失编号5、6，第20、21页表格空白无对应序号内容")
    ]
    assert guard_number_claims(items, None, CROSS_PAGE_TEXT) == []


def test_missing_number_found_elsewhere_in_report_dropped() -> None:
    items: List[Dict[str, Any]] = [_item("第11页病害表缺失编号5、6")]
    assert guard_number_claims(items, None, CROSS_PAGE_TEXT) == []


def test_real_missing_number_kept_and_verified() -> None:
    items: List[Dict[str, Any]] = [_item("第11页病害表缺失编号9、10")]
    kept = guard_number_claims(items, None, CROSS_PAGE_TEXT)
    assert len(kept) == 1
    assert kept[0].get(SEQUENCE_VERIFIED_KEY) is True


def test_non_sequence_field_not_affected() -> None:
    items: List[Dict[str, Any]] = [
        _item("第1页表格空白无签字", field="封面-签字", type_name="字段缺失")
    ]
    assert len(guard_number_claims(items, None, CROSS_PAGE_TEXT)) == 1

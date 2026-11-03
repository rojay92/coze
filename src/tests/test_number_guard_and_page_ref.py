"""页码归一与数字断言守卫的回归测试

覆盖三个线上误报根因：
1. page 字段自带「第X页」被二次套壳 → 输出「（第第3页页）」；
2. 裸「缺28」不命中守卫关键词，条目直接穿过不做复核；
3. 折返序列（85 → 186 → 87，缺 86）被当成 85→186 大区间跳号裁决。
"""

from typing import Any, Dict, List

from graphs.nodes._issue_merge_helper import page_ref_text, slim_audit_items
from graphs.nodes._number_claim_guard import (
    SEQUENCE_VERIFIED_KEY,
    guard_number_claims,
)


def _report_text() -> str:
    return """【第29页】
缺陷序号 | 缺陷描述
1 | 28 | 裂缝长度 360mm
29 | 裂缝宽度 0.2mm
【第91页】
85 | 蜂窝麻面
186 | 露筋
【第92页】
86 | 保护层厚度不足
87 | 空洞
"""


def test_page_ref_text_strips_wrapper() -> None:
    assert page_ref_text("第3页") == "3"
    assert page_ref_text("3页") == "3"
    assert page_ref_text("第 7 页") == "7"
    assert page_ref_text("第91-92页") == "91-92"
    assert page_ref_text("第9~10页") == "9-10"
    assert page_ref_text("") == ""


def test_slim_audit_items_has_no_duplicated_page_wrapper() -> None:
    items: List[Dict[str, Any]] = [
        {
            "aNo": 1,
            "field": "检测鉴定人",
            "type": "字段缺失",
            "match": "不通过",
            "summary": "签字表对应内容为空",
            "page": "第第3页页",
        }
    ]
    out = slim_audit_items(items)
    assert "第第" not in out[0]["summary"]
    assert "（第3页）" in out[0]["summary"]


def test_bare_missing_keyword_enters_guard_and_drops_when_present() -> None:
    """「缺28」原来不命中关键词，现在应进复核；28 在原文独立出现 → 判伪影丢弃"""
    items: List[Dict[str, Any]] = [
        {
            "field": "缺陷序号",
            "type": "编号不一致",
            "match": "不通过",
            "summary": "第29页缺陷序号缺28，仅出现29、128（第29页）",
        }
    ]
    out = guard_number_claims(items, None, _report_text())
    assert out == []


def test_folded_sequence_prefers_point_missing() -> None:
    """「从85跳至186后又回到87，缺86号」按点名缺失复核，86 存在 → 丢弃"""
    items: List[Dict[str, Any]] = [
        {
            "field": "缺陷序号",
            "type": "编号不一致",
            "match": "不通过",
            "summary": "从85跳至186后又回到87，缺86号（第91-92页）",
        }
    ]
    out = guard_number_claims(items, None, _report_text())
    assert out == []


def test_real_missing_number_is_kept_and_marked() -> None:
    """确实不存在的编号仍需保留并打上已核实标记，避免被后续降级"""
    items: List[Dict[str, Any]] = [
        {
            "field": "缺陷序号",
            "type": "编号不一致",
            "match": "不通过",
            "summary": "第29页缺陷序号缺99，仅出现29、128（第29页）",
        }
    ]
    out = guard_number_claims(items, None, _report_text())
    assert len(out) == 1
    assert out[0].get(SEQUENCE_VERIFIED_KEY) is True


def test_non_sequence_field_keeps_untouched() -> None:
    """描述类字段不带序号/编号关键词，不应被守卫误伤"""
    items: List[Dict[str, Any]] = [
        {
            "field": "缺陷描述",
            "type": "错别字",
            "match": "不通过",
            "summary": "裂缝长度误写为360m（第151页）",
        }
    ]
    out = guard_number_claims(items, None, _report_text())
    assert len(out) == 1
    assert out[0].get(SEQUENCE_VERIFIED_KEY) is None


def _table_report_text() -> str:
    return """【第12页】
表5-3 病害情况调查表
序号    病害部位        病害描述
4       桥面            轻微网裂
5       支座            轻微锈蚀
【第13页】
6       伸缩缝          杂物堵塞
7       栏杆            局部变形
"""


def test_missing_with_field_noun_enters_guard() -> None:
    """「缺序号5、6」此前不匹配缺失正则、整条绕过守卫；现在须进复核，5、6 存在 → 丢弃"""
    items: List[Dict[str, Any]] = [
        {
            "field": "表5-3病害情况调查表序号",
            "type": "编号不一致",
            "match": "不通过",
            "summary": "表5-3病害情况调查表缺序号5、6（第12、13页）",
        }
    ]
    out = guard_number_claims(items, None, _table_report_text())
    assert out == []


def test_page_reference_not_treated_as_missing_number() -> None:
    """「缺少封面（第3页）」里的页码不能被当成被点名缺失的编号 3"""
    items: List[Dict[str, Any]] = [
        {
            "field": "封面签发序号",
            "type": "编号不一致",
            "match": "不通过",
            "summary": "缺少封面签发的编号（第3页）",
        }
    ]
    out = guard_number_claims(items, None, _table_report_text())
    assert len(out) == 1
    assert out[0].get(SEQUENCE_VERIFIED_KEY) is None

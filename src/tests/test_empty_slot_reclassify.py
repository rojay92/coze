"""空括号/空项改判单测（S11：内容空缺属格式异常，不属字段缺失）"""
from typing import Any, Dict, List

from graphs.nodes._audit_item_schema import read_items
from graphs.nodes.format_audit_node import (
    _empty_slot_items,
    _merge_empty_slot_items,
    _reclassify_missing_field_items,
    _to_content_payload,
)

# 线上原样样本中的三处空槽
_TEXT = (
    "【第1页】\n工程概况\n"
    "全线长度约9981.918米（含 ）\n"
    "线路长约 。\n"
    "包括 。\n"
)


def test_empty_slot_items_cover_bracket_and_blank_value() -> None:
    """空括号、量值位为空、列举位为空都能被确定性检出，且归「格式异常」"""
    items = _empty_slot_items(_TEXT)
    assert len(items) >= 3
    for item in items:
        assert item["type"] == "格式异常"
        assert item["field"] == "空括号/空项"
        assert item["match"] == "不通过"


def test_empty_slot_items_ignore_normal_sentence() -> None:
    """正常句子不得被误判为空槽"""
    text = "【第1页】\n本工程包括桥梁12座、隧道3座，全长9981.918米。\n"
    assert _empty_slot_items(text) == []


def test_missing_field_reclassified_to_format() -> None:
    """段落名 + 内容空缺措辞的「字段缺失」改判为格式异常"""
    items: List[Dict[str, Any]] = [
        {
            "field": "工程概况",
            "type": "字段缺失",
            "match": "不通过",
            "summary": "工程概况段落存在多处内容空缺：“全线长度约9981.918米（含 ）”“线路长约 。”“包括 。”（第1页）",
        }
    ]
    reclassified = _reclassify_missing_field_items(items)
    assert reclassified[0]["type"] == "格式异常"
    assert reclassified[0]["field"] == "空括号/空项"


def test_real_missing_field_kept() -> None:
    """具体字段名 + 值为空，仍判字段缺失，不被改判"""
    items: List[Dict[str, Any]] = [
        {"field": "报告编号", "type": "字段缺失", "match": "不通过", "summary": "报告编号值位为空（第2页）"},
        {"field": "委托单位", "type": "字段缺失", "match": "不通过", "summary": "表格委托单位单元格未填写（第3页）"},
    ]
    reclassified = _reclassify_missing_field_items(items)
    assert [item["type"] for item in reclassified] == ["字段缺失", "字段缺失"]


def test_empty_slot_items_merged_into_one() -> None:
    """多处空槽全篇合并为 1 条，摘要写明处数"""
    items: List[Dict[str, Any]] = [
        {"field": "第5章", "type": "错别字", "match": "不通过", "summary": "“混泥土”应为“混凝土”（第5页）"},
        {"field": "空括号/空项", "type": "格式异常", "match": "不通过", "summary": "第1页“（含 ）”出现空括号/空项（第1页）"},
        {"field": "空括号/空项", "type": "格式异常", "match": "不通过", "summary": "第1页“线路长约 。”出现空括号/空项（第1页）"},
    ]
    merged = _merge_empty_slot_items(items)
    empty_slot = [item for item in merged if item["field"] == "空括号/空项"]
    assert len(empty_slot) == 1
    assert "共2处" in empty_slot[0]["summary"]
    assert len(merged) == 2


def test_payload_reports_format_issue_not_missing_field() -> None:
    """整篇模式的结论：原样样本输出格式异常条目，且不再出现字段缺失"""
    result: Dict[str, Any] = {
        "status": "不通过",
        "审核内容": [
            {
                "field": "工程概况",
                "type": "字段缺失",
                "match": "不通过",
                "summary": "工程概况段落存在多处内容空缺：“全线长度约9981.918米（含 ）”“线路长约 。”“包括 。”（第1页）",
            }
        ],
    }
    payload = _to_content_payload(result, _empty_slot_items(_TEXT))
    details = payload["details"]
    assert payload["status"] == "不通过"
    # 11 类审核项固定全量列出；只有命中的审核项带明细
    assert len(details) == 11
    assert all(d["subStatus"] == "通过" for d in details if d["reviewContent"] != "格式异常")
    detail = next(d for d in details if d["reviewContent"] == "格式异常")
    assert "空括号/空项" in detail["reviewValue"]
    assert next(d for d in details if d["reviewContent"] == "字段缺失")["reviewValue"] == "未发现"

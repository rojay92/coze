"""封面审核必填字段（报告编号/工程名称）缺失判定单测

背景：封面字段为空原先被「文档内容格式审核」判为字段缺失不通过，
现统一交由封面审核节点判定，避免同一问题在两处重复判定。
"""
from typing import Any, Dict, List

from graphs.nodes.cover_audit_node import (
    _cover_field_count,
    _merge_required_comparisons,
    _normalize_status,
    _required_missing_comparisons,
)


def _diff(field: str, report: str, lims: str, result: str) -> Dict[str, Any]:
    """构造 field_diff 单项"""
    return {"field": field, "report": report, "lims": lims, "result": result}


def test_required_missing_items_for_empty_cover_fields() -> None:
    """报告侧为空且 LIMS 有值 → 输出字段缺失条目，matched=不一致"""
    field_diff: List[Dict[str, Any]] = [
        _diff("报告编号", "", "BG2024-001", "报告缺失"),
        _diff("工程名称", "", "某小区住宅项目", "报告缺失"),
        _diff("委托单位", "", "某公司", "报告缺失"),
    ]
    items = _required_missing_comparisons(field_diff)
    assert [item["field"] for item in items] == ["报告编号", "工程名称"]
    assert all(item["matched"] == "不一致" and item["cover"] == "" for item in items)
    assert "字段缺失" in str(items[0]["summary"])
    assert "BG2024-001" in str(items[0]["summary"])


def test_both_missing_not_judged_as_missing_field() -> None:
    """LIMS 侧同样为空（双方缺失）时不判字段缺失，避免无依据判不通过"""
    field_diff: List[Dict[str, Any]] = [
        _diff("报告编号", "", "", "双方缺失"),
        _diff("工程名称", "某小区住宅项目", "某小区住宅项目", "一致"),
    ]
    assert _required_missing_comparisons(field_diff) == []


def test_merge_overrides_model_pending_conclusion() -> None:
    """模型给出待确认时，必填字段缺失的确定性结论覆盖该字段"""
    comparisons: List[Dict[str, Any]] = [
        {"field": "报告编号", "cover": "", "system": "BG2024-001", "matched": "待确认"},
        {"field": "工程名称", "cover": "某小区住宅项目", "system": "某小区住宅项目", "matched": "一致"},
    ]
    required = _required_missing_comparisons([_diff("报告编号", "", "BG2024-001", "报告缺失")])
    merged = _merge_required_comparisons(comparisons, required)
    assert len(merged) == 2
    matched_map: Dict[str, str] = {str(item["field"]): str(item["matched"]) for item in merged}
    assert matched_map["报告编号"] == "不一致"
    assert matched_map["工程名称"] == "一致"
    assert _normalize_status("待确认", merged) == "不通过"


def test_cover_field_count_ignores_meta_keys() -> None:
    """只识别到封面标记但未抽到字段时，字段数为 0（属于抽取失败，不判字段缺失）"""
    assert _cover_field_count({"isCover": True}) == 0
    assert _cover_field_count({"isCover": True, "coverMessage": "已识别封面"}) == 0
    assert _cover_field_count({"isCover": True, "报告编号": "BG2024-001"}) == 1

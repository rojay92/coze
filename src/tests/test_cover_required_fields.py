"""封面审核必填字段（报告编号/工程名称）缺失判定单测

背景：封面字段为空原先被「文档内容格式审核」判为字段缺失不通过，
现统一交由封面审核节点判定，避免同一问题在两处重复判定。
"""
from typing import Any, Dict, List

from graphs.nodes.cover_audit_node import (
    _assemble_details,
    _cover_field_count,
    _merge_required_details,
    _normalize_status,
    _normalize_sub_status,
    _required_missing_details,
)


def _diff(field: str, report: str, lims: str, result: str) -> Dict[str, Any]:
    """构造 field_diff 单项"""
    return {"field": field, "report": report, "lims": lims, "result": result}


def test_required_missing_items_for_empty_cover_fields() -> None:
    """报告侧为空且 LIMS 有值 → 输出字段缺失条目，subStatus=不一致"""
    field_diff: List[Dict[str, Any]] = [
        _diff("报告编号", "", "BG2024-001", "报告缺失"),
        _diff("工程名称", "", "某小区住宅项目", "报告缺失"),
        _diff("委托单位", "", "某公司", "报告缺失"),
    ]
    items = _required_missing_details(field_diff)
    assert [item["reviewContent"] for item in items] == ["报告编号", "工程名称"]
    assert all(item["subStatus"] == "不一致" and item["rptReviewValue"] == "" for item in items)
    assert items[0]["reviewValue"] == "BG2024-001"
    assert "字段缺失" in str(items[0]["summary"])
    assert "BG2024-001" in str(items[0]["summary"])


def test_both_missing_not_judged_as_missing_field() -> None:
    """LIMS 侧同样为空（双方缺失）时不判字段缺失，避免无依据判不通过"""
    field_diff: List[Dict[str, Any]] = [
        _diff("报告编号", "", "", "双方缺失"),
        _diff("工程名称", "某小区住宅项目", "某小区住宅项目", "一致"),
    ]
    assert _required_missing_details(field_diff) == []


def test_merge_overrides_model_pending_conclusion() -> None:
    """模型给出待确认/一致时，必填字段缺失的确定性结论覆盖该字段"""
    details: List[Dict[str, Any]] = [
        {"reviewContent": "报告编号", "reviewValue": "BG2024-001", "rptReviewValue": "", "subStatus": "一致"},
        {"reviewContent": "工程名称", "reviewValue": "某小区住宅项目", "rptReviewValue": "某小区住宅项目", "subStatus": "一致"},
    ]
    required = _required_missing_details([_diff("报告编号", "", "BG2024-001", "报告缺失")])
    merged = _merge_required_details(details, required)
    assert len(merged) == 2
    sub_status_map: Dict[str, str] = {str(item["reviewContent"]): str(item["subStatus"]) for item in merged}
    assert sub_status_map["报告编号"] == "不一致"
    assert sub_status_map["工程名称"] == "一致"
    assert _normalize_status("待确认", merged) == "不通过"


def test_cover_field_count_ignores_meta_keys() -> None:
    """只识别到封面标记但未抽到字段时，字段数为 0（属于抽取失败，不判字段缺失）"""
    assert _cover_field_count({"isCover": True}) == 0
    assert _cover_field_count({"isCover": True, "coverMessage": "已识别封面"}) == 0
    assert _cover_field_count({"isCover": True, "报告编号": "BG2024-001"}) == 1


def test_assemble_details_maps_legacy_model_output() -> None:
    """模型按历史写法（field/cover/system/matched）输出时，映射为新的 details 键"""
    raw: Dict[str, Any] = {
        "status": "待确认",
        "comparisons": [
            {"field": "报告编号", "cover": "BG2024-001", "system": "BG2024-001", "matched": "一致"},
            {"field": "工程名称", "cover": "A 项目", "system": "B 项目", "matched": "不一致"},
        ],
    }
    field_diff: List[Dict[str, Any]] = [
        _diff("报告编号", "BG2024-001", "BG2024-001", "一致"),
        _diff("工程名称", "A 项目", "B 项目", "不一致"),
    ]
    details = _assemble_details(raw, field_diff)
    assert [item["index"] for item in details] == [1, 2]
    assert details[0]["reviewValue"] == "BG2024-001"
    assert details[0]["rptReviewValue"] == "BG2024-001"
    assert details[1]["subStatus"] == "不一致"
    assert "不一致" in str(details[1]["summary"])
    # 外壳原为待确认且存在不一致子项 → 归一为不通过
    assert _normalize_status(raw.get("status"), details) == "不通过"


def test_pending_values_normalized_to_pass_and_same() -> None:
    """原「待确认/无法判定」：子项归一为一致，外壳归一为通过（无中间态）"""
    assert _normalize_sub_status("待确认") == "一致"
    assert _normalize_sub_status("无法判定") == "一致"
    assert _normalize_sub_status("不一致") == "不一致"
    assert _normalize_status("待确认", []) == "通过"
    assert _normalize_status("跳过", []) == "通过"
    assert _normalize_status("不通过", []) == "不通过"

"""封面内容审核（cover_audit）字段比对口径测试

覆盖口径：
1. details 只列 coverData 实际抽取到的字段（不论一致/不一致/空结论都列出），reviewContent 为字段中文名；
2. reportNo↔reportCode、engName↔engNameNew、entrustUnit、sampleName、archivesName(检测项目)、issueDate 可直接比对；
3. LIMS 侧无值（未取到 / LIMS 不提供该字段）→ 该项 subStatus 为空字符串；
4. limsCoverData 为空（取数失败 / 声明无封面）→ 整体 status 为空字符串；
5. 报告侧一个封面字段都没抽到 → details 为空数组、status 为空字符串；
6. 未抽到的字段不作为审核项；coverData 中多出的自定义字段也列出但结论为空字符串。
"""
import json
from typing import Any, Dict, List

from graphs.nodes.cover_audit_node import cover_audit_node
from graphs.state import CoverAuditInput

_MAPPABLE_LABELS: List[str] = ["报告编号", "工程名称", "委托单位", "样品名称", "检测项目", "签发日期"]


class _DummyRuntime:
    """节点未使用 runtime.context，占位即可"""

    context: Any = None


def _payload(raw: str) -> Dict[str, Any]:
    return json.loads(raw)


def _audit(cover_data: Dict[str, Any], lims_data: Dict[str, Any]) -> Dict[str, Any]:
    out = cover_audit_node(
        CoverAuditInput(hasCover="是", coverData=cover_data, limsCoverData=lims_data),
        None,
        _DummyRuntime(),
    )
    return _payload(out.rptCoverAudit)


def _row(payload: Dict[str, Any], label: str) -> Dict[str, Any]:
    matched = [row for row in payload["details"] if row["reviewContent"] == label]
    assert len(matched) == 1, f"未找到唯一明细行: {label}"
    return matched[0]


_COVER: Dict[str, Any] = {
    "isCover": True,
    "reportNo": "BG20230710001",
    "engName": "某某住宅楼工程",
    "entrustUnit": "某某建设有限公司",
    "sampleName": "C30 混凝土",
    "archivesName": "混凝土抗压强度",
    "issueDate": "2023年7月10日",
}

_LIMS: Dict[str, Any] = {
    "reportCode": "BG20230710001",
    "engNameNew": "某某住宅楼工程",
    "entrustUnit": "某某建设有限公司",
    "sampleName": "C30混凝土",
    "archivesName": "混凝土抗压强度",
    "issueDate": "2023-07-10",
}


def test_all_consistent_is_pass_and_lists_extracted_items() -> None:
    """六项可映射字段两侧一致（含日期/空白归一）：status=通过，details 只含抽取到的 6 项"""
    payload = _audit(_COVER, _LIMS)
    assert payload["label"] == "报告封面审核"
    assert payload["status"] == "通过"
    details = payload["details"]
    assert [row["reviewContent"] for row in details] == _MAPPABLE_LABELS
    assert [row["index"] for row in details] == list(range(1, len(_MAPPABLE_LABELS) + 1))
    assert all(row["subStatus"] == "一致" for row in details)
    assert _row(payload, "报告编号")["rptReviewValue"] == "BG20230710001"
    assert _row(payload, "报告编号")["reviewValue"] == "BG20230710001"


def test_value_diff_is_fail_and_still_lists_items() -> None:
    """存在不一致：该行 subStatus=不一致，整体不通过；一致项依然全部列出"""
    lims: Dict[str, Any] = dict(_LIMS)
    lims["entrustUnit"] = "另一家建设有限公司"
    payload = _audit(_COVER, lims)
    assert payload["status"] == "不通过"
    assert len(payload["details"]) == len(_MAPPABLE_LABELS)
    entrust_row = _row(payload, "委托单位")
    assert entrust_row["subStatus"] == "不一致"
    assert entrust_row["reviewValue"] == "另一家建设有限公司"
    assert _row(payload, "报告编号")["subStatus"] == "一致"


def test_lims_missing_field_is_empty_substatus() -> None:
    """LIMS 缺某字段：该项 subStatus 为空字符串，其余一致时整体仍通过"""
    lims: Dict[str, Any] = {key: value for key, value in _LIMS.items() if key != "sampleName"}
    payload = _audit(_COVER, lims)
    assert payload["status"] == "通过"
    sample_row = _row(payload, "样品名称")
    assert sample_row["subStatus"] == ""
    assert "LIMS 系统未获取到该数据" in sample_row["summary"]


def test_lims_empty_is_empty_status() -> None:
    """limsCoverData 为空（LIMS 取数失败 / 声明无封面）：status 为空字符串，各项 subStatus 为空字符串"""
    payload = _audit(_COVER, {})
    assert payload["status"] == ""
    assert len(payload["details"]) == len(_MAPPABLE_LABELS)
    assert all(row["subStatus"] == "" for row in payload["details"])


def test_no_cover_field_extracted_is_empty_details() -> None:
    """报告侧一个封面字段都没抽到：details 为空数组、status 为空字符串"""
    payload = _audit({"isCover": True, "coverMessage": "未识别到封面"}, _LIMS)
    assert payload["details"] == []
    assert payload["status"] == ""


def test_not_extracted_fields_are_not_listed() -> None:
    """报告侧只抽到报告编号：details 只有「报告编号」一项，未抽到的字段不作为审核项"""
    payload = _audit({"isCover": True, "reportNo": "BG20230710001"}, _LIMS)
    assert [row["reviewContent"] for row in payload["details"]] == ["报告编号"]
    assert _row(payload, "报告编号")["subStatus"] == "一致"
    assert payload["status"] == "通过"


def test_lims_not_covering_field_is_empty_substatus() -> None:
    """LIMS 不提供的字段（样品编号等）：subStatus 为空字符串，不判不一致"""
    cover: Dict[str, Any] = dict(_COVER)
    cover["sampleNo"] = "YP20230710001"
    payload = _audit(cover, _LIMS)
    sample_no_row = _row(payload, "样品编号")
    assert sample_no_row["subStatus"] == ""
    assert sample_no_row["rptReviewValue"] == "YP20230710001"
    assert payload["status"] == "通过"


def test_missing_report_field_is_not_fail() -> None:
    """报告侧未抽到必填字段（如工程名称）：不作为审核项列出，不判不通过"""
    cover: Dict[str, Any] = {key: value for key, value in _COVER.items() if key != "engName"}
    payload = _audit(cover, _LIMS)
    labels: List[str] = [row["reviewContent"] for row in payload["details"]]
    assert "工程名称" not in labels
    assert labels == ["报告编号", "委托单位", "样品名称", "检测项目", "签发日期"]
    assert payload["status"] == "通过"


def test_extra_cover_field_is_listed_with_empty_substatus() -> None:
    """coverData 里多出的自定义字段也要列出，LIMS 无对应项 → 结论为空字符串"""
    cover: Dict[str, Any] = dict(_COVER)
    cover["buildingUnit"] = "某某开发有限公司"
    payload = _audit(cover, _LIMS)
    extra_row = _row(payload, "buildingUnit")
    assert extra_row["rptReviewValue"] == "某某开发有限公司"
    assert extra_row["reviewValue"] == ""
    assert extra_row["subStatus"] == ""
    assert payload["status"] == "通过"

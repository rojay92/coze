"""封面内容审核（cover_audit）字段比对口径测试

覆盖口径：
1. details 固定列出全部 13 个封面项（不论一致/不一致/空结论，都不过滤），reviewContent 为字段中文名；
2. reportNo↔reportCode、engName↔engNameNew、entrustUnit、sampleName、archivesName(检测项目)、issueDate 可直接比对；
3. 任一侧无值（报告未抽到 / LIMS 未取到 / LIMS 不提供该字段）→ 该项 subStatus 为空字符串；
4. limsCoverData 为空（取数失败 / 声明无封面）→ 整体 status 为空字符串；
5. 报告侧一个封面字段都没抽到 → details 为空数组、status 为空字符串；
6. 不再校验「报告侧必填字段缺失」，也不因结论通过/不通过而少列明细。
"""
import json
from typing import Any, Dict, List

from graphs.nodes.cover_audit_node import cover_audit_node
from graphs.state import CoverAuditInput

_ALL_LABELS: List[str] = [
    "报告编号",
    "工程名称",
    "委托单位",
    "样品名称",
    "样品编号",
    "规格型号",
    "生产厂家",
    "委托日期",
    "检测日期",
    "检测项目",
    "签发日期",
    "检测单位",
    "检测类别",
]


class _DummyRuntime:
    """节点未使用 runtime.context，占位即可"""

    context: Any = None


def _payload(raw: str) -> Dict[str, Any]:
    return json.loads(raw)


def _audit(cover_data: Dict[str, Any], lims_data: Dict[str, Any]) -> Dict[str, Any]:
    out = cover_audit_node(
        CoverAuditInput(coverData=cover_data, limsCoverData=lims_data),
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


def test_all_consistent_is_pass_and_lists_all_items() -> None:
    """六项可映射字段两侧一致（含日期/空白归一）：status=通过，13 项全部列出"""
    payload = _audit(_COVER, _LIMS)
    assert payload["label"] == "报告封面审核"
    assert payload["status"] == "通过"
    details = payload["details"]
    assert [row["reviewContent"] for row in details] == _ALL_LABELS
    assert [row["index"] for row in details] == list(range(1, len(_ALL_LABELS) + 1))
    for label in ["报告编号", "工程名称", "委托单位", "样品名称", "检测项目", "签发日期"]:
        assert _row(payload, label)["subStatus"] == "一致"
    assert _row(payload, "报告编号")["rptReviewValue"] == "BG20230710001"
    assert _row(payload, "报告编号")["reviewValue"] == "BG20230710001"


def test_value_diff_is_fail_and_still_lists_all_items() -> None:
    """存在不一致：该行 subStatus=不一致，整体不通过；其余项（含一致项）依然全部列出"""
    lims: Dict[str, Any] = dict(_LIMS)
    lims["entrustUnit"] = "另一家建设有限公司"
    payload = _audit(_COVER, lims)
    assert payload["status"] == "不通过"
    assert len(payload["details"]) == len(_ALL_LABELS)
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
    """limsCoverData 为空（LIMS 取数失败）：整体 status 为空字符串，全部项 subStatus 为空字符串"""
    payload = _audit(_COVER, {})
    assert payload["status"] == ""
    assert len(payload["details"]) == len(_ALL_LABELS)
    assert all(row["subStatus"] == "" for row in payload["details"])


def test_no_cover_field_extracted_is_empty_details() -> None:
    """报告侧一个封面字段都没抽到：details 为空数组、status 为空字符串"""
    payload = _audit({"isCover": True, "coverMessage": "未识别到封面"}, _LIMS)
    assert payload["details"] == []
    assert payload["status"] == ""


def test_not_extracted_fields_are_listed_with_empty_substatus() -> None:
    """报告侧只抽到报告编号：其余 12 项仍列出，rptReviewValue 为空、subStatus 为空字符串"""
    payload = _audit({"isCover": True, "reportNo": "BG20230710001"}, _LIMS)
    assert len(payload["details"]) == len(_ALL_LABELS)
    assert payload["status"] == "通过"
    eng_row = _row(payload, "工程名称")
    assert eng_row["rptReviewValue"] == ""
    assert eng_row["subStatus"] == ""
    assert "报告封面未提取到" in eng_row["summary"]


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
    """报告侧缺必填字段（如工程名称）不再判不通过：该项仍列出但结论为空字符串，整体通过"""
    cover: Dict[str, Any] = {key: value for key, value in _COVER.items() if key != "engName"}
    payload = _audit(cover, _LIMS)
    eng_row = _row(payload, "工程名称")
    assert eng_row["reviewValue"] == "某某住宅楼工程"
    assert eng_row["subStatus"] == ""
    assert payload["status"] == "通过"

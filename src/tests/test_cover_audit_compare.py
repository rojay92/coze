"""封面内容审核（cover_audit）字段比对口径测试

覆盖新口径：
1. details 行 = coverData 中实际抽到的字段，reviewContent 为字段中文名；
2. reportNo↔reportCode、engName↔engNameNew、entrustUnit、sampleName、archivesName(检测项目)、issueDate 可直接比对；
3. LIMS 未取到该字段 → 该项 subStatus 为空字符串；
4. limsCoverData 为空（取数失败 / 声明无封面 / 报告未抽到字段）→ 整体 status 为空字符串；
5. 不再校验「报告侧必填字段缺失」。
"""
import json
from typing import Any, Dict

from graphs.nodes.cover_audit_node import cover_audit_node
from graphs.state import CoverAuditInput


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


def test_all_consistent_is_pass() -> None:
    """六项可映射字段两侧一致（含日期/空白归一）：status=通过，行=已抽到字段数"""
    payload = _audit(_COVER, _LIMS)
    assert payload["label"] == "报告封面审核"
    assert payload["status"] == "通过"
    details = payload["details"]
    assert [row["reviewContent"] for row in details] == [
        "报告编号",
        "工程名称",
        "委托单位",
        "样品名称",
        "检测项目",
        "签发日期",
    ]
    assert [row["index"] for row in details] == [1, 2, 3, 4, 5, 6]
    assert all(row["subStatus"] == "一致" for row in details)
    assert details[0]["rptReviewValue"] == "BG20230710001"
    assert details[0]["reviewValue"] == "BG20230710001"


def test_value_diff_is_fail() -> None:
    """存在不一致：该行 subStatus=不一致，整体 status=不通过"""
    lims: Dict[str, Any] = dict(_LIMS)
    lims["entrustUnit"] = "另一家建设有限公司"
    payload = _audit(_COVER, lims)
    assert payload["status"] == "不通过"
    entrust_rows = [row for row in payload["details"] if row["reviewContent"] == "委托单位"]
    assert len(entrust_rows) == 1
    assert entrust_rows[0]["subStatus"] == "不一致"
    assert entrust_rows[0]["reviewValue"] == "另一家建设有限公司"


def test_lims_missing_field_is_empty_substatus() -> None:
    """LIMS 缺某字段：该项 subStatus 为空字符串，其余一致时整体仍通过"""
    lims: Dict[str, Any] = {key: value for key, value in _LIMS.items() if key != "sampleName"}
    payload = _audit(_COVER, lims)
    assert payload["status"] == "通过"
    sample_rows = [row for row in payload["details"] if row["reviewContent"] == "样品名称"]
    assert len(sample_rows) == 1
    assert sample_rows[0]["subStatus"] == ""
    assert "LIMS 系统未获取到该数据" in sample_rows[0]["summary"]


def test_lims_empty_is_empty_status() -> None:
    """limsCoverData 为空（LIMS 取数失败）：整体 status 为空字符串，每项 subStatus 为空字符串"""
    payload = _audit(_COVER, {})
    assert payload["status"] == ""
    assert len(payload["details"]) == 6
    assert all(row["subStatus"] == "" for row in payload["details"])


def test_fields_not_extracted_produce_no_row() -> None:
    """报告侧未抽到的字段不产出明细行（如只抽到报告编号）"""
    payload = _audit({"isCover": True, "reportNo": "BG20230710001"}, _LIMS)
    assert len(payload["details"]) == 1
    assert payload["details"][0]["reviewContent"] == "报告编号"
    assert payload["status"] == "通过"


def test_lims_not_covering_field_is_empty_substatus() -> None:
    """LIMS 不提供的字段（样品编号等）：subStatus 为空字符串，不判不一致"""
    cover: Dict[str, Any] = dict(_COVER)
    cover["sampleNo"] = "YP20230710001"
    payload = _audit(cover, _LIMS)
    sample_no_rows = [row for row in payload["details"] if row["reviewContent"] == "样品编号"]
    assert len(sample_no_rows) == 1
    assert sample_no_rows[0]["subStatus"] == ""
    assert payload["status"] == "通过"


def test_missing_report_field_is_not_fail() -> None:
    """报告侧缺必填字段（如工程名称）不再判不通过：该字段不产出行，整体通过"""
    cover: Dict[str, Any] = {key: value for key, value in _COVER.items() if key != "engName"}
    payload = _audit(cover, _LIMS)
    assert "工程名称" not in [row["reviewContent"] for row in payload["details"]]
    assert payload["status"] == "通过"

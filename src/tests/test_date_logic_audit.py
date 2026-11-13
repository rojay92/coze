"""报告日期逻辑审核节点（rpt_date_logic_audit）行为约束

覆盖：
1) 取值只用 reportData / originBaseData / entrustData 三份结构化数据，不读报告正文；
2) 报告日期逐份与该份原始记录的日期比对：试验日期优先取该份原始记录，缺失才回落报告；
3) 只有规则两端日期都可解析才纳入 details，缺失规则不输出；
4) 输出结构为 label + status + details[index,reviewContent,reviewValue,subStatus,summary]，
   其他字段（fileItem/audited_dates/date_sources/rules/suggestions/tsummary）均已删除；
5) 多份原始记录的明细拼成扁平 details，index 全局连续；reviewValue 中来源于原始记录的日期
   标注「（原始记录《文件名》）」；
6) 通过项 summary 固定为「日期先后逻辑符合要求」，不通过项写明原因；
7) 无原始记录时按报告+委托单审核一次，明细放顶层 details；无可比规则时 status=通过 且 details=[]。
"""
import json
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from graphs.nodes.rpt_date_logic_audit_node import rpt_date_logic_audit_node
from graphs.state import OriginBaseDataItem, RptDateLogicAuditInput

PASS_SUMMARY: str = "日期先后逻辑符合要求"


def _run(
    report_data: Dict[str, Any],
    origin_files: Optional[List[Dict[str, Any]]] = None,
    entrust_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """origin_files 每项形如 {"fileName": "origin_1.pdf", "fileData": {...}}"""
    origin_base: List[OriginBaseDataItem] = []
    for idx, item in enumerate(origin_files or [], start=1):
        origin_base.append(
            OriginBaseDataItem(
                fileIndex=idx,
                fileName=str(item.get("fileName", "") or f"origin_{idx}.pdf"),
                fileData=item.get("fileData") if isinstance(item.get("fileData"), dict) else {},
            )
        )
    output = rpt_date_logic_audit_node(
        RptDateLogicAuditInput(
            reportData=report_data,
            originBaseData=origin_base,
            entrustData=entrust_data or {},
        ),
        {},
        SimpleNamespace(context=None),
    )
    payload: Dict[str, Any] = json.loads(output.rptDateAudit)
    assert payload.get("label") == "报告日期逻辑性审核"
    assert set(payload.keys()) == {"label", "status", "details"}
    return payload


def _contents(payload: Dict[str, Any]) -> List[str]:
    return [str(row.get("reviewContent", "")) for row in payload.get("details", [])]


def _failed(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [row for row in payload.get("details", []) if row.get("subStatus") == "不通过"]


def test_only_report_date_passes_with_empty_details() -> None:
    """只有报告日期 → 无可比规则 → 通过且 details 为空"""
    payload = _run({"reportDate": "2026-07-31"})

    assert payload["status"] == "通过"
    assert payload["details"] == []


def test_no_date_at_all_passes_with_empty_details() -> None:
    payload = _run({})

    assert payload["status"] == "通过"
    assert payload["details"] == []


def test_missing_rule_skipped() -> None:
    """缺失日期的规则直接跳过，只有 R3 两端齐全"""
    payload = _run({"reportDate": "2026-07-31", "testDate": "2026-07-20"})

    assert len(payload["details"]) == 1
    only = payload["details"][0]
    assert only["index"] == 1
    assert only["reviewContent"] == "试验日期不晚于报告日期"
    assert only["subStatus"] == "通过"
    assert only["summary"] == PASS_SUMMARY
    assert only["reviewValue"] == "试验日期2026-07-20（报告），报告日期2026-07-31（报告）"


def test_all_report_dates_audit_five_rules() -> None:
    payload = _run(
        {
            "formDate": "2026-07-08",
            "receiveDate": "2026-07-09",
            "testDate": "2026-07-10",
            "reportDate": "2026-07-31",
        }
    )

    assert _contents(payload) == [
        "成型日期不晚于报告日期",
        "收样日期不晚于报告日期",
        "试验日期不晚于报告日期",
        "成型日期不晚于收样日期",
        "收样日期不晚于试验日期",
    ]
    assert [row["index"] for row in payload["details"]] == [1, 2, 3, 4, 5]
    assert payload["status"] == "通过"
    assert all(row["subStatus"] == "通过" for row in payload["details"])


def test_violation_detected_with_reason() -> None:
    payload = _run({"testDate": "2026-08-05", "reportDate": "2026-07-31"})

    assert payload["status"] == "不通过"
    failed = _failed(payload)
    assert len(failed) == 1
    assert failed[0]["reviewContent"] == "试验日期不晚于报告日期"
    assert "晚于 报告日期 2026-07-31（报告）" in failed[0]["summary"]
    assert "不符合「试验日期≤报告日期」" in failed[0]["summary"]


def test_report_text_input_removed_and_three_sources_available() -> None:
    """reportText 入参已删除，originBaseData（按文件分组）/ entrustData 已加入"""
    fields = RptDateLogicAuditInput.model_fields
    assert "reportText" not in fields
    assert "reportData" in fields
    assert "originBaseData" in fields
    assert "entrustData" in fields


def test_origin_record_supplies_test_date_when_report_missing() -> None:
    """报告缺试验日期时用原始记录 testDate 补全，并在 reviewValue 标注文件名"""
    payload = _run(
        {"reportDate": "2026-07-31"},
        origin_files=[{"fileName": "origin_1.pdf", "fileData": {"testDate": "2026年7月20日"}}],
    )

    assert payload["status"] == "通过"
    only = payload["details"][0]
    assert only["reviewContent"] == "试验日期不晚于报告日期"
    assert only["reviewValue"] == "试验日期2026年7月20日（原始记录《origin_1.pdf》），报告日期2026-07-31（报告）"


def test_origin_record_test_date_takes_priority_over_report() -> None:
    """报告也有 testDate 时仍按该份原始记录的试验日期比对（逐份独立）"""
    payload = _run(
        {"testDate": "2026-07-10", "reportDate": "2026-07-31"},
        origin_files=[{"fileName": "origin_1.pdf", "fileData": {"testDate": "2026-08-05"}}],
    )

    assert payload["status"] == "不通过"
    failed = _failed(payload)
    assert len(failed) == 1
    assert "试验日期2026-08-05（原始记录《origin_1.pdf》）" in failed[0]["reviewValue"]


def test_multi_files_details_flattened_with_continuous_index() -> None:
    """多份原始记录 → 扁平 details，index 连续，各自带文件名"""
    payload = _run(
        {"reportDate": "2026-07-31"},
        origin_files=[
            {"fileName": "origin_1.pdf", "fileData": {"testDate": "2026-07-10"}},
            {"fileName": "origin_2.pdf", "fileData": {"testDate": "2026-08-05"}},
        ],
    )

    assert payload["status"] == "不通过"
    assert [row["index"] for row in payload["details"]] == [1, 2]
    assert "（原始记录《origin_1.pdf》）" in payload["details"][0]["reviewValue"]
    assert "（原始记录《origin_2.pdf》）" in payload["details"][1]["reviewValue"]
    assert payload["details"][0]["subStatus"] == "通过"
    assert payload["details"][1]["subStatus"] == "不通过"


def test_entrust_supplies_dates_and_audits_entrust_rules() -> None:
    """委托单提供委托日期/成型日期/收样日期，参与 R6/R7/R8 判定"""
    payload = _run(
        {"testDate": "2026-07-20", "reportDate": "2026-07-31"},
        entrust_data={
            "entrustDate": "2026-07-01",
            "moldingDate": "2026-07-02",
            "sampleReceiveTime": "2026-07-03",
        },
    )

    assert set(_contents(payload)) == {
        "成型日期不晚于报告日期",
        "收样日期不晚于报告日期",
        "试验日期不晚于报告日期",
        "成型日期不晚于收样日期",
        "收样日期不晚于试验日期",
        "委托日期不晚于收样日期",
        "委托日期不晚于试验日期",
        "委托日期不晚于报告日期",
    }
    assert payload["status"] == "通过"


def test_entrust_date_after_receive_date_flagged() -> None:
    """委托日期晚于收样日期 → 委托日期不晚于收样日期 判不通过"""
    payload = _run(
        {"reportDate": "2026-07-31"},
        entrust_data={"entrustDate": "2026-07-10", "sampleReceiveTime": "2026-07-03"},
    )

    assert payload["status"] == "不通过"
    failed = _failed(payload)
    assert len(failed) == 1
    assert failed[0]["reviewContent"] == "委托日期不晚于收样日期"
    assert "核实" not in failed[0]["summary"]
    assert "不符合「委托日期≤收样日期」" in failed[0]["summary"]


def test_report_value_takes_priority_over_entrust() -> None:
    """同一日期报告有值时优先用报告，委托单只作兜底"""
    payload = _run(
        {"receiveDate": "2026-07-09", "reportDate": "2026-07-31"},
        entrust_data={"sampleReceiveTime": "2026-07-03"},
    )

    only = payload["details"][0]
    assert only["reviewContent"] == "收样日期不晚于报告日期"
    assert only["reviewValue"] == "收样日期2026-07-09（报告），报告日期2026-07-31（报告）"


def _report_with_single_detection() -> Dict[str, Any]:
    """报告侧：检测日期为单点，其余日期齐备（委托日期只从委托单取）"""
    return {
        "formDate": "2026-07-02",
        "receiveDate": "2026-07-03",
        "testDate": "2026-07-05",
        "detectionDate": "2026-07-06",
        "issueDate": "2026-07-31",
        "reportDate": "2026-07-31",
    }


def _report_with_span_detection() -> Dict[str, Any]:
    """报告侧：检测日期为时间段（委托日期只从委托单取）"""
    return {
        "formDate": "2026-07-02",
        "receiveDate": "2026-07-03",
        "testDate": "2026-07-05",
        "detectionDate": "",
        "detectionStartDate": "2026-07-04",
        "detectionEndDate": "2026-07-08",
        "issueDate": "2026-07-31",
        "reportDate": "2026-07-31",
    }


def test_single_detection_date_enables_r9_to_r12() -> None:
    """检测日期为单点 → 追加 R9-R12 四条检测日期规则"""
    payload = _run(
        _report_with_single_detection(),
        entrust_data={"entrustDate": "2026-07-01"},
    )

    contents = set(_contents(payload))
    assert {
        "试验日期不晚于检测日期",
        "检测日期不晚于报告日期",
        "收样日期不晚于检测日期",
        "委托日期不晚于检测日期",
    } <= contents
    assert "检测开始日期不晚于检测结束日期" not in contents
    assert payload["status"] == "通过"


def test_span_detection_date_enables_span_rules() -> None:
    """检测日期为时间段 → 追加 R13-R18，且不再输出单点检测日期规则"""
    payload = _run(
        _report_with_span_detection(),
        entrust_data={"entrustDate": "2026-07-01"},
    )

    contents = set(_contents(payload))
    assert {
        "检测开始日期不晚于检测结束日期",
        "检测开始日期不晚于试验日期",
        "试验日期不晚于检测结束日期",
        "检测结束日期不晚于报告日期",
        "收样日期不晚于检测开始日期",
        "委托日期不晚于检测开始日期",
    } <= contents
    assert "检测日期不晚于报告日期" not in contents
    assert "试验日期不晚于检测日期" not in contents
    assert payload["status"] == "通过"


def test_detection_rules_absent_without_detection_date() -> None:
    """报告没抽到检测日期 → 只跑公共 R1-R8，不出现任何检测日期规则"""
    payload = _run(
        {
            "entrustDate": "2026-07-01",
            "formDate": "2026-07-02",
            "receiveDate": "2026-07-03",
            "testDate": "2026-07-05",
            "reportDate": "2026-07-31",
        }
    )

    contents = set(_contents(payload))
    assert not any("检测" in item for item in contents)
    assert "试验日期不晚于报告日期" in contents


def test_detection_date_before_test_date_flagged() -> None:
    """检测日期早于试验日期 → R9 判不通过"""
    report: Dict[str, Any] = _report_with_single_detection()
    report["detectionDate"] = "2026-07-04"
    payload = _run(report)

    failed = _failed(payload)
    assert payload["status"] == "不通过"
    assert [row["reviewContent"] for row in failed] == ["试验日期不晚于检测日期"]
    assert "不符合「试验日期≤检测日期」" in failed[0]["summary"]


def test_span_end_after_report_date_flagged() -> None:
    """检测结束日期晚于报告日期 → R16 判不通过"""
    report: Dict[str, Any] = _report_with_span_detection()
    report["detectionEndDate"] = "2026-08-01"
    report["reportDate"] = "2026-07-31"
    payload = _run(report)

    failed = [row for row in _failed(payload) if row["reviewContent"] == "检测结束日期不晚于报告日期"]
    assert len(failed) == 1
    assert payload["status"] == "不通过"


def test_detection_details_index_continuous_across_files() -> None:
    """多份原始记录：检测日期规则逐份输出，index 仍全局连续"""
    payload = _run(
        _report_with_single_detection(),
        origin_files=[
            {"fileName": "origin_1.pdf", "fileData": {"testDate": "2026-07-05"}},
            {"fileName": "origin_2.pdf", "fileData": {"testDate": "2026-07-06"}},
        ],
    )

    indexes = [row["index"] for row in payload["details"]]
    assert indexes == list(range(1, len(indexes) + 1))
    assert payload["status"] == "通过"


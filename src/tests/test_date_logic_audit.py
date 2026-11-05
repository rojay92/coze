"""报告日期逻辑审核节点（date_logic_audit）行为约束

覆盖：
1) 取值只认 reportData + 报告正文兜底，不引用原始记录；
2) 只有规则两端日期都可解析才纳入审核，缺失规则不输出 skipped_rules；
3) 一条可比规则都没有时判「通过」，并在 tsummary 说明本次不进行日期逻辑审核。
"""
import json
from types import SimpleNamespace
from typing import Any, Dict, List

from graphs.nodes.date_logic_audit_node import date_logic_audit_node
from graphs.state import DateLogicAuditInput


def _run(report_data: Dict[str, Any], report_text: str = "") -> Dict[str, Any]:
    output = date_logic_audit_node(
        DateLogicAuditInput(reportData=report_data, reportText=report_text),
        {},
        SimpleNamespace(context=None),
    )
    payload: Dict[str, Any] = json.loads(output.rptDateAudit)
    return payload


def _rule_ids(payload: Dict[str, Any]) -> List[str]:
    return [str(rule.get("id", "")) for rule in payload.get("rules", [])]


def test_only_report_date_passes_with_explanatory_tsummary() -> None:
    """只有报告日期 → 无可比规则 → 通过，并说明本次不进行日期逻辑审核"""
    payload = _run({"reportDate": "2026-07-31"})

    assert payload["status"] == "通过"
    assert payload["rules"] == []
    assert payload["audited_dates"] == {"报告日期": "2026-07-31"}
    assert payload["tsummary"] == (
        "报告中仅包含报告日期，不存在可相互比较的日期组合，本次不进行日期逻辑审核"
    )


def test_no_date_at_all_passes_with_other_explanatory_tsummary() -> None:
    payload = _run({})

    assert payload["status"] == "通过"
    assert payload["rules"] == []
    assert payload["audited_dates"] == {}
    assert payload["tsummary"] == "报告中未提取到可审核的日期，本次不进行日期逻辑审核"


def test_skipped_rules_field_removed() -> None:
    """缺失日期的规则直接跳过，输出中不再有 skipped_rules 键"""
    payload = _run({"reportDate": "2026-07-31", "testDate": "2026-07-20"})

    assert "skipped_rules" not in payload
    # 只有 试验日期→报告日期（R3）两端齐全
    assert _rule_ids(payload) == ["R3"]
    assert payload["status"] == "通过"


def test_all_dates_present_audits_five_rules() -> None:
    payload = _run(
        {
            "formDate": "2026-07-08",
            "receiveDate": "2026-07-09",
            "testDate": "2026-07-10",
            "reportDate": "2026-07-31",
        }
    )

    assert _rule_ids(payload) == ["R1", "R2", "R3", "R4", "R5"]
    assert payload["status"] == "通过"
    assert payload["tsummary"] == "报告实际包含的日期所涉规则（R1、R2、R3、R4、R5）先后逻辑均符合要求"


def test_violation_detected_and_suggested() -> None:
    payload = _run({"testDate": "2026-08-05", "reportDate": "2026-07-31"})

    assert payload["status"] == "不通过"
    assert _rule_ids(payload) == ["R3"]
    assert "试验日期 2026-08-05 晚于 报告日期 2026-07-31" in (
        payload["rules"][0].get("summary") or ""
    )
    assert "核实试验日期不晚于报告日期" in payload["suggestions"]


def test_text_fallback_when_structured_date_missing() -> None:
    """结构化字段为空时用报告正文兜底，不从其它来源取数"""
    payload = _run({}, "……报告日期：2026年7月31日……")

    assert payload["audited_dates"] == {"报告日期": "2026年7月31日"}
    assert "报告中仅包含报告日期" in payload["tsummary"]


def test_origin_record_date_no_longer_used() -> None:
    """原「原始记录试验日期」兜底已移除：入参不再接受该来源"""
    assert "originRecordData" not in DateLogicAuditInput.model_fields

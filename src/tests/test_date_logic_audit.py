"""报告日期逻辑审核节点（rpt_date_logic_audit）行为约束

覆盖：
1) 取值只用 reportData / originRecordData / entrustData 三份结构化数据（报告优先，其次原始记录，再次委托单），
   报告正文入参 reportText 已移除；
2) 只有规则两端日期都可解析才纳入审核，缺失规则不输出 skipped_rules；
3) 一条可比规则都没有时判「通过」，并在 tsummary 说明本次不进行日期逻辑审核；
4) 委托日期（来自委托单）参与 R6/R7/R8 三条先后逻辑规则；
5) label 固定为「报告日期逻辑性审核」。
"""
import json
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from graphs.nodes.rpt_date_logic_audit_node import rpt_date_logic_audit_node
from graphs.state import OriginBaseDataItem, RptDateLogicAuditInput


def _run(
    report_data: Dict[str, Any],
    origin_record_data: Optional[Dict[str, Any]] = None,
    entrust_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    origin_base: List[OriginBaseDataItem] = []
    if origin_record_data is not None:
        origin_base = [
            OriginBaseDataItem(fileIndex=1, fileName="origin_1.pdf", fileData=origin_record_data)
        ]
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
    if origin_base:
        items: Any = payload.get("fileItem")
        assert isinstance(items, list) and len(items) == 1
        single: Any = items[0]
        assert isinstance(single, dict)
        assert payload.get("label") == "报告日期逻辑性审核"
        return single
    return payload


def _rule_ids(payload: Dict[str, Any]) -> List[str]:
    return [str(rule.get("id", "")) for rule in payload.get("rules", [])]


def test_only_report_date_passes_with_explanatory_tsummary() -> None:
    """只有报告日期 → 无可比规则 → 通过，并说明本次不进行日期逻辑审核"""
    payload = _run({"reportDate": "2026-07-31"})

    assert payload["status"] == "通过"
    assert payload["rules"] == []
    assert payload["audited_dates"] == {"报告日期": "2026-07-31"}
    assert payload["date_sources"] == {"报告日期": "报告"}
    assert payload["tsummary"] == (
        "三份数据中仅包含报告日期，不存在可相互比较的日期组合，本次不进行日期逻辑审核"
    )


def test_no_date_at_all_passes_with_other_explanatory_tsummary() -> None:
    payload = _run({})

    assert payload["status"] == "通过"
    assert payload["rules"] == []
    assert payload["audited_dates"] == {}
    assert payload["tsummary"] == "未从报告、原始记录、委托单中提取到可审核的日期，本次不进行日期逻辑审核"


def test_skipped_rules_field_removed() -> None:
    """缺失日期的规则直接跳过，输出中不再有 skipped_rules 键"""
    payload = _run({"reportDate": "2026-07-31", "testDate": "2026-07-20"})

    assert "skipped_rules" not in payload
    # 只有 试验日期→报告日期（R3）两端齐全
    assert _rule_ids(payload) == ["R3"]
    assert payload["status"] == "通过"


def test_all_report_dates_present_audits_five_rules() -> None:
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
    assert payload["tsummary"] == "实际取到的日期所涉规则（R1、R2、R3、R4、R5）先后逻辑均符合要求"


def test_violation_detected_and_suggested() -> None:
    payload = _run({"testDate": "2026-08-05", "reportDate": "2026-07-31"})

    assert payload["status"] == "不通过"
    assert _rule_ids(payload) == ["R3"]
    assert "试验日期 2026-08-05（报告）晚于 报告日期 2026-07-31（报告）" in (
        payload["rules"][0].get("summary") or ""
    )
    assert "核实试验日期不晚于报告日期" in payload["suggestions"]


def test_report_text_input_removed_and_three_sources_available() -> None:
    """reportText 入参已删除，originBaseData（按文件分组）/ entrustData 已加入"""
    fields = RptDateLogicAuditInput.model_fields
    assert "reportText" not in fields
    assert "reportData" in fields
    assert "originBaseData" in fields
    assert "entrustData" in fields


def test_origin_record_supplies_test_date_when_report_missing() -> None:
    """报告缺试验日期时，用原始记录 testDate 补全并参与 R3"""
    payload = _run(
        {"reportDate": "2026-07-31"},
        origin_record_data={"testDate": "2026年7月20日"},
    )

    assert payload["audited_dates"]["试验日期"] == "2026年7月20日"
    assert payload["date_sources"]["试验日期"] == "原始记录"
    assert _rule_ids(payload) == ["R3"]
    assert payload["status"] == "通过"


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

    assert payload["date_sources"]["委托日期"] == "委托单"
    assert payload["date_sources"]["成型日期"] == "委托单"
    assert payload["date_sources"]["收样日期"] == "委托单"
    assert set(_rule_ids(payload)) == {"R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8"}
    assert payload["status"] == "通过"


def test_entrust_date_after_receive_date_flagged() -> None:
    """委托日期晚于收样日期 → R6 不通过"""
    payload = _run(
        {"reportDate": "2026-07-31"},
        entrust_data={"entrustDate": "2026-07-10", "sampleReceiveTime": "2026-07-03"},
    )

    assert payload["status"] == "不通过"
    assert _rule_ids(payload) == ["R2", "R6", "R8"]
    assert payload["rules"][1]["status"] == "不通过"
    assert "核实委托日期不晚于收样日期" in payload["suggestions"]


def test_report_value_takes_priority_over_entrust() -> None:
    """同一日期报告有值时优先用报告，委托单只作兜底"""
    payload = _run(
        {"receiveDate": "2026-07-09", "reportDate": "2026-07-31"},
        entrust_data={"sampleReceiveTime": "2026-07-03"},
    )

    assert payload["audited_dates"]["收样日期"] == "2026-07-09"
    assert payload["date_sources"]["收样日期"] == "报告"

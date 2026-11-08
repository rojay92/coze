"""数据取不到时不允许判不合规：各审核节点应输出待确认 + reason"""
import json
from typing import Any, Dict

import pytest

from graphs.state import (
    CoverAuditInput,
    InstrumentAuditInput,
    OriginFormatAuditInput,
    RecordCrosscheckInput,
    RptInstrumentAuditInput,
    RptStandardAuditInput,
)
from graphs.nodes.record_crosscheck_node import record_crosscheck_node
from graphs.nodes.cover_audit_node import cover_audit_node
from graphs.nodes.instrument_audit_node import instrument_audit_node
from graphs.nodes.rpt_instrument_audit_node import rpt_instrument_audit_node
from graphs.nodes.rpt_standard_audit_node import rpt_standard_audit_node


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def _payload(raw: str) -> Dict[str, Any]:
    data = json.loads(raw)
    assert isinstance(data, dict)
    return data


def test_record_crosscheck_missing_origin_is_pending() -> None:
    """原始记录结构化数据为空：待确认、不产出不合规比对项"""
    out = record_crosscheck_node(
        RecordCrosscheckInput(
            reportData={"reportNo": "BG20230710001", "testStandards": ["GB 50204-2015"]},
            entrustData={"reportNo": "BG20230710001"},
            originRecordData={},
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.originRecordAudit)
    assert payload["status"] == "待确认"
    assert payload["comparisons"] == []
    assert payload["reason"]


def test_cover_audit_lims_error_is_pending() -> None:
    """LIMS 封面取数失败：待确认 + reason，comparisons 置空"""
    out = cover_audit_node(
        CoverAuditInput(
            reportText="检测报告 报告编号 BG20230710001 工程名称 某某工程",
            coverData={"isCover": True},
            limsCoverData={},
            coverLimsStatus={"status": "error", "message": "网络异常"},
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptCoverAudit)
    assert payload["status"] == "待确认"
    assert payload["comparisons"] == []
    assert "网络异常" in payload["reason"]


def test_instrument_audit_missing_origin_is_pending() -> None:
    """原始记录未解析出仪器数据：待确认，不判不合规"""
    out = instrument_audit_node(
        InstrumentAuditInput(
            originRecordData={"recordNo": "JL001", "testDate": "2023-07-15"},
            originTexts=["原始记录 记录编号 JL001 检测日期 2023-07-15 第1页 共1页 检测项目 混凝土抗压强度"],
            limsEquipmentData={"equipment": []},
            limsEquipmentStatus={"status": "error", "message": "接口失败"},
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptDevAudit)
    assert payload["label"] == "仪器有效性审核"
    assert payload["status"] == "待确认"
    assert payload["instrument_review"] == []
    assert payload["reason"]


def test_rpt_instrument_audit_lims_error_is_pending() -> None:
    """报告侧仪器：LIMS 台账取不到时不判超期/不适配，输出待确认"""
    out = rpt_instrument_audit_node(
        RptInstrumentAuditInput(
            reportData={
                "equipment": [{"equipmentCode": "YQ-0012", "equipmentName": "混凝土回弹仪"}],
                "testDate": "2023-07-15",
            },
            originRecordData={},
            limsEquipmentData={"equipment": []},
            limsEquipmentStatus={"status": "error", "message": "接口失败"},
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.originDevAudit)
    assert payload["label"] == "原始记录仪器一致性审核"
    assert payload["status"] == "待确认"
    assert payload["reason"]


def test_rpt_standard_audit_no_standard_is_pending() -> None:
    """报告与原始记录两侧均无标准编号：待确认，不再判不合规"""
    out = rpt_standard_audit_node(
        RptStandardAuditInput(
            reportData={"reportNo": "BG20230710001"},
            reportText="检测报告正文，未标注检测依据",
            StdAudit="",
            limsStandardData={"standards": []},
            limsStandardStatus={"status": "error", "message": "接口失败"},
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptStdAudit)
    assert payload["status"] == "待确认"
    assert payload["details"] == []
    assert payload["reason"]


def test_origin_format_audit_invalid_file_is_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    """文件存在但无检测数据/样品信息：判定为无效原始记录文件，结论待确认"""
    from graphs.nodes import origin_format_audit_node as node_module

    def _fake_llm(ctx: Any, config: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "status": "不合规",
            "overall_summary": "无效原始记录文件：缺少检测数据与样品信息",
            "non_compliant_items": [
                {"field": "检测数据", "match": "不通过", "summary": "缺少检测数据", "type": "字段缺失"}
            ],
        }

    monkeypatch.setattr(node_module, "call_review_llm", _fake_llm)

    out = node_module.origin_format_audit_node(
        OriginFormatAuditInput(
            originTexts=["原始记录 第1页 共1页"],
            originRecordData={"recordNo": "JL001"},
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.contexAudit)
    assert payload["status"] == "待确认"
    assert payload["non_compliant_items"] == []
    assert "无效原始记录文件" in payload["reason"]
    # 无效原始记录仍需标记为无效（0），下游据此跳过审核
    assert _payload(out.InvalidOrg)["status"] == "0"

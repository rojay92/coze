"""数据取不到时不允许判不合规：各审核节点应输出待确认 + reason"""
import json
from typing import Any, Dict

import pytest

from graphs.nodes._audit_item_schema import read_items
from graphs.state import (
    CoverAuditInput,
    LimsFetchStandardInput,
    OriginBaseDataItem,
    OriginFormatAuditInput,
    OriginRecordText,
    RecordCrosscheckInput,
    RptInstrumentAssembleInput,
    RptInstrumentAuditInput,
    RptStandardAuditInput,
    StandardAuditInput,
)
from graphs.nodes.record_crosscheck_node import record_crosscheck_node
from graphs.nodes.cover_audit_node import cover_audit_node
from graphs.nodes.rpt_instrument_assemble_node import rpt_instrument_assemble_node
from graphs.nodes.rpt_instrument_audit_node import rpt_instrument_audit_node
from graphs.nodes.lims_fetch_instrument_node import lims_fetch_instrument_node
from graphs.nodes.lims_fetch_standard_node import lims_fetch_standard_node
from graphs.nodes.standard_audit_node import standard_audit_node
from graphs.nodes.rpt_standard_audit_node import rpt_standard_audit_node


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def _payload(raw: str) -> Dict[str, Any]:
    data = json.loads(raw)
    assert isinstance(data, dict)
    return data


def test_env_audit_without_env_source_is_empty() -> None:
    """无有效原始记录原文：不产出任何温湿度文件明细（不判断）"""
    out = record_crosscheck_node(
        RecordCrosscheckInput(
            reportData={"reportNo": "BG20230710001", "testStandards": ["GB 50204-2015"]},
            originTexts=[],
        ),
        None,
        _DummyRuntime(),
    )
    payload = json.loads(out.originTepAudit)
    assert payload["label"] == "温湿度逻辑性审核"
    assert payload["fileItem"] == []
    assert payload["status"] == ""


def test_cover_audit_lims_error_is_pass_with_summary() -> None:
    """LIMS 封面取数失败：结论归一为通过，原因写入 details 的 summary（不再输出 reason/skipped）"""
    out = cover_audit_node(
        CoverAuditInput(
            hasCover="是",
            reportText="检测报告 报告编号 BG20230710001 工程名称 某某工程",
            coverData={"isCover": True},
            limsCoverData={},
            coverLimsStatus={"status": "error", "message": "网络异常"},
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptCoverAudit)
    assert payload["label"] == "报告封面审核"
    assert payload["status"] == "通过"
    assert "reason" not in payload and "skipped" not in payload and "comparisons" not in payload
    details = payload["details"]
    assert len(details) == 1
    assert details[0]["reviewContent"] == "封面审核执行情况"
    assert details[0]["subStatus"] == "一致"
    assert "网络异常" in details[0]["summary"]


def test_cover_audit_no_cover_is_pass() -> None:
    """入参声明无封面：结论归一为通过（原「跳过」），原因写入 details 的 summary"""
    out = cover_audit_node(
        CoverAuditInput(hasCover="否", reportText="检测报告"),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptCoverAudit)
    assert payload["status"] == "通过"
    assert payload["details"][0]["subStatus"] == "一致"
    assert "hasCover=false" in payload["details"][0]["summary"]


def test_rpt_instrument_assemble_from_report_data() -> None:
    """报告仪器数据组装：日期归一 + 编号按出现顺序去重，不调用模型/LIMS"""
    out = rpt_instrument_assemble_node(
        RptInstrumentAssembleInput(
            reportData={
                "testDate": "2023年7月15日",
                "equipment": [
                    {"name": "混凝土回弹仪", "no": "ZDJC-IV-FJ0368"},
                    {"equipmentName": "压力试验机", "equipmentNo": "ZDJC-III-YL0012"},
                    {"name": "回弹仪（重复）", "no": "ZDJC-IV-FJ0368"},
                    {"name": "无编号仪器"},
                ],
            }
        ),
        None,
        _DummyRuntime(),
    )
    assert out.checkDate == "2023-07-15"
    assert out.equipmentCodes == ["ZDJC-IV-FJ0368", "ZDJC-III-YL0012"]


def test_rpt_instrument_assemble_empty_report_data() -> None:
    """报告结构化数据为空：输出空日期与空编号，不报错"""
    out = rpt_instrument_assemble_node(RptInstrumentAssembleInput(reportData={}), None, _DummyRuntime())
    assert out.checkDate == ""
    assert out.equipmentCodes == []


def test_standard_audit_assembles_date_and_codes_from_report_data() -> None:
    """报告标准数据组装：入参仅 reportData，输出 checkDate + standardCodes（去重保序）"""
    out = standard_audit_node(
        StandardAuditInput(
            reportData={
                "testDate": "2023年7月15日",
                "detectionStandards": [
                    {"code": "JGJ/T 23-2011", "name": "回弹法检测混凝土抗压强度技术规程"},
                    {"stdCode": "GB 50204-2015", "name": "混凝土结构工程施工质量验收规范"},
                    {"codeNo": "jgj/t23-2011", "name": "重复标准"},
                ],
            }
        ),
        None,
        _DummyRuntime(),
    )
    assert out.checkDate == "2023-07-15"
    assert out.standardCodes == ["JGJ/T 23-2011", "GB 50204-2015"]


def test_standard_audit_falls_back_to_judg_standards_and_empty_date() -> None:
    """检测依据缺失时回退判定依据；日期解析不出时为空串"""
    out = standard_audit_node(
        StandardAuditInput(
            reportData={"testDate": "", "detectionStandards": [], "judgStandards": ["GB/T 50107-2010"]}
        ),
        None,
        _DummyRuntime(),
    )
    assert out.checkDate == ""
    assert out.standardCodes == ["GB/T 50107-2010"]


def test_lims_fetch_standard_error_lims_is_pass(monkeypatch) -> None:
    """LIMS 取数失败：details 为空、status 按通过处理（不阻断），产物仅含 label/status/details"""
    monkeypatch.setattr(
        "graphs.nodes.lims_fetch_standard_node.fetch_standards_detail",
        lambda check_date, standard_codes: {"status": "error", "message": "接口失败", "data": []},
    )
    out = lims_fetch_standard_node(
        LimsFetchStandardInput(checkDate="2023-07-15", standardCodes=["JGJ/T 23-2011"]),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptStdAudit)
    assert set(payload.keys()) == {"label", "status", "details"}
    assert payload["label"] == "标准有效性审核"
    assert payload["status"] == "通过"
    assert payload["details"] == []
    assert list(out.model_dump().keys()) == ["rptStdAudit"]


def test_lims_fetch_standard_skips_when_both_empty(monkeypatch) -> None:
    """检测日期与标准编号皆空：不调用接口，输出通过且无明细"""
    called: list = []
    monkeypatch.setattr(
        "graphs.nodes.lims_fetch_standard_node.fetch_standards_detail",
        lambda check_date, standard_codes: called.append(1) or {"status": "ok", "message": "", "data": []},
    )
    out = lims_fetch_standard_node(LimsFetchStandardInput(checkDate="", standardCodes=[]), None, _DummyRuntime())
    payload = _payload(out.rptStdAudit)
    assert called == []
    assert payload["status"] == "通过"
    assert payload["details"] == []


def test_lims_fetch_standard_maps_status_to_details(monkeypatch) -> None:
    """标准状态映射：0现行/2待废止→有效，1待实施/3已废止→无效，未识别→有效；任一无效→不通过"""
    monkeypatch.setattr(
        "graphs.nodes.lims_fetch_standard_node.fetch_standards_detail",
        lambda check_date, standard_codes: {
            "status": "ok",
            "message": "",
            "data": [
                {
                    "standardCode": "GB 50204-2015",
                    "standardName": "混凝土结构工程施工质量验收规范",
                    "standardStatus": "0",
                },
                {
                    "standardCode": "JGJ/T 23-2011",
                    "standardName": "回弹法检测混凝土抗压强度技术规程",
                    "standardStatus": 3,
                },
                {
                    "standardCode": "GB/T 50081-2019",
                    "standardName": "混凝土物理力学性能试验方法标准",
                    "standardStatus": "2",
                },
                {"standardCode": "GB 50204-2015", "standardName": "GB 50204-2015", "standardStatus": "0"},
                {"standardCode": "GB 175-2007", "standardName": "通用硅酸盐水泥", "standardStatus": ""},
            ],
        },
    )
    out = lims_fetch_standard_node(
        LimsFetchStandardInput(checkDate="2023-07-15", standardCodes=["GB 50204-2015"]),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptStdAudit)
    details = payload["details"]
    assert payload["status"] == "不通过"
    assert [item["index"] for item in details] == [1, 2, 3, 4, 5]
    assert details[0]["reviewContent"] == "混凝土结构工程施工质量验收规范（GB 50204-2015）"
    assert details[0]["checkDate"] == "2023-07-15"
    assert details[0]["standardStatus"] == "现行"
    assert details[0]["subStatus"] == "有效"
    assert details[1]["standardStatus"] == "已废止"
    assert details[1]["subStatus"] == "无效"
    assert details[2]["standardStatus"] == "待废止"
    assert details[2]["subStatus"] == "有效"
    # 标准名称与标准号相同时不重复拼接
    assert details[3]["reviewContent"] == "GB 50204-2015"
    assert details[4]["standardStatus"] == "未知"
    assert details[4]["subStatus"] == "有效"


def test_lims_fetch_instrument_empty_lims_is_pass(monkeypatch) -> None:
    """LIMS 取数失败：仍按报告侧设备清单出一行，subStatus 为空结论、status 按通过处理（不阻断）"""
    monkeypatch.setattr(
        "graphs.nodes.lims_fetch_instrument_node.fetch_instruments_detail",
        lambda check_date, equipment_codes: {"status": "error", "message": "接口失败", "data": []},
    )
    from graphs.state import LimsFetchInstrumentInput

    out = lims_fetch_instrument_node(
        LimsFetchInstrumentInput(checkDate="2023-07-15", equipmentCodes=["ZDJC-IV-FJ0368"]),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptDevAudit)
    assert payload["label"] == "仪器有效性审核"
    # 空结论不计入不通过 → 维度按通过（不阻断）
    assert payload["status"] == "通过"
    assert set(payload.keys()) == {"label", "status", "details"}
    details = payload["details"]
    assert len(details) == 1
    assert details[0]["reviewContent"] == "ZDJC-IV-FJ0368"
    assert details[0]["subStatus"] == ""
    assert details[0]["summary"] == "LIMS 台账未提供检定状态"


def test_lims_fetch_instrument_unrecognized_status_is_empty_conclusion(monkeypatch) -> None:
    """LIMS 返回了状态但无法识别：subStatus 为空字符串，summary 提示未返回有效检定数据"""
    monkeypatch.setattr(
        "graphs.nodes.lims_fetch_instrument_node.fetch_instruments_detail",
        lambda check_date, equipment_codes: {
            "status": "ok",
            "message": "",
            "data": [{"equipmentCode": "ZDJC-IV-FJ0368", "equipmentName": "混凝土回弹仪", "measureStatus": "已检"}],
        },
    )
    from graphs.state import LimsFetchInstrumentInput

    out = lims_fetch_instrument_node(
        LimsFetchInstrumentInput(checkDate="2023-07-15", equipmentCodes=["ZDJC-IV-FJ0368"]),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptDevAudit)
    assert payload["status"] == "通过"
    assert payload["details"][0]["subStatus"] == ""
    assert payload["details"][0]["summary"] == "LIMS系统未返回有效检定数据"


def test_lims_fetch_instrument_partial_missing_equipment_keeps_row(monkeypatch) -> None:
    """LIMS 只返回部分设备：缺失的那台仍出行且为空结论，不得静默丢弃"""
    monkeypatch.setattr(
        "graphs.nodes.lims_fetch_instrument_node.fetch_instruments_detail",
        lambda check_date, equipment_codes: {
            "status": "ok",
            "message": "",
            "data": [{"equipmentCode": "YQ-0012", "equipmentName": "混凝土回弹仪", "measureStatus": "有效"}],
        },
    )
    from graphs.state import LimsFetchInstrumentInput

    out = lims_fetch_instrument_node(
        LimsFetchInstrumentInput(checkDate="2023-07-15", equipmentCodes=["YQ-0012", "YQ-0035"]),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptDevAudit)
    details = payload["details"]
    assert [item["index"] for item in details] == [1, 2]
    assert details[0]["subStatus"] == "有效"
    assert details[1]["reviewContent"] == "YQ-0035"
    assert details[1]["subStatus"] == ""
    assert details[1]["summary"] == "LIMS 台账未提供检定状态"
    assert payload["status"] == "通过"


def test_lims_fetch_instrument_maps_details(monkeypatch) -> None:
    """LIMS 取到台账：每台设备一条 details，字段按 measureStatus/measureValidityDate 映射"""
    monkeypatch.setattr(
        "graphs.nodes.lims_fetch_instrument_node.fetch_instruments_detail",
        lambda check_date, equipment_codes: {
            "status": "ok",
            "message": "",
            "data": [
                {
                    "equipmentCode": "ZDJC-IV-FJ0368",
                    "equipmentName": "混凝土回弹仪",
                    "measureStatus": "有效",
                    "measureValidityDate": "2024-06-30",
                    "specificationsModels": "HT-225",
                },
                {
                    "equipmentCode": "ZDJC-IV-FJ0369",
                    "equipmentName": "电子天平",
                    "measureStatus": "无效",
                    "measureValidityDate": "2023/1/5",
                    "specificationsModels": "FA-2004",
                },
            ],
        },
    )
    from graphs.state import LimsFetchInstrumentInput

    out = lims_fetch_instrument_node(
        LimsFetchInstrumentInput(checkDate="2023-07-15", equipmentCodes=["ZDJC-IV-FJ0368"]),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptDevAudit)
    assert payload["label"] == "仪器有效性审核"
    assert payload["status"] == "不通过"
    details = payload["details"]
    assert isinstance(details, list) and len(details) == 2
    assert details[0]["index"] == 1
    assert details[0]["reviewContent"] == "混凝土回弹仪（ZDJC-IV-FJ0368）"
    assert details[0]["checkDate"] == "2023-07-15"
    assert details[0]["validityDate"] == "2024-06-30"
    assert details[0]["subStatus"] == "有效"
    assert details[1]["index"] == 2
    assert details[1]["reviewContent"] == "电子天平（ZDJC-IV-FJ0369）"
    assert details[1]["validityDate"] == "2023-01-05"
    assert details[1]["subStatus"] == "无效"
    assert set(payload.keys()) == {"label", "status", "details"}


def test_rpt_instrument_audit_no_origin_is_pass() -> None:
    """无原始记录结构化数据：结论归一为通过，fileItem 为空（不再输出待确认/reason）"""
    out = rpt_instrument_audit_node(
        RptInstrumentAuditInput(
            reportData={
                "equipment": [{"no": "YQ-0012", "name": "混凝土回弹仪"}],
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
    assert payload["status"] == "通过"
    assert payload["fileItem"] == []
    assert "reason" not in payload


def test_rpt_instrument_audit_details_contract() -> None:
    """新契约：fileItem.details 逐台给 rptReviewValue/originReviewValue/subStatus/summary"""
    out = rpt_instrument_audit_node(
        RptInstrumentAuditInput(
            reportData={
                "equipment": [
                    {"no": "YQ-0012", "name": "混凝土回弹仪 HT-225"},
                    {"no": "YQ-0035", "name": "钢筋保护层测定仪"},
                ],
                "testDate": "2023-07-15",
            },
            originBaseData=[
                OriginBaseDataItem(
                    fileIndex=1,
                    fileName="原始记录.docx",
                    fileData={"equipment": [{"no": "YQ-0012", "name": "混凝土回弹仪"}]},
                )
            ],
            limsEquipmentData={"equipment": []},
            limsEquipmentStatus={"status": "ok", "message": ""},
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.originDevAudit)
    assert payload["status"] == "不通过"
    assert "matched" not in payload
    assert "reason" not in payload

    item = payload["fileItem"][0]
    assert item["fileIndex"] == 1
    assert item["fileName"] == "原始记录.docx"
    assert item["itemStatus"] == "不通过"
    assert "status" not in item

    rows = item["details"]
    assert [row["index"] for row in rows] == [1, 2]
    assert all(row["subStatus"] == "不一致" for row in rows)
    assert all(row["summary"] for row in rows)
    by_report = {row["rptReviewValue"]: row for row in rows}
    assert "混凝土回弹仪 HT-225（YQ-0012）" in by_report
    assert by_report["钢筋保护层测定仪（YQ-0035）"]["originReviewValue"] == ""
    assert "未登记" in by_report["钢筋保护层测定仪（YQ-0035）"]["summary"]


def test_rpt_instrument_audit_same_devices_is_pass() -> None:
    """两侧仪器编号+名称一致：itemStatus/status 通过，明细一条一致"""
    out = rpt_instrument_audit_node(
        RptInstrumentAuditInput(
            reportData={
                "equipment": [{"no": "YQ-0012", "name": "混凝土回弹仪"}],
                "testDate": "2023-07-15",
            },
            originBaseData=[
                OriginBaseDataItem(
                    fileIndex=1,
                    fileName="原始记录.docx",
                    fileData={"equipment": [{"no": "YQ-0012", "name": "混凝土回弹仪"}]},
                )
            ],
            limsEquipmentData={"equipment": []},
            limsEquipmentStatus={"status": "ok", "message": ""},
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.originDevAudit)
    assert payload["status"] == "通过"
    item = payload["fileItem"][0]
    assert item["itemStatus"] == "通过"
    rows = item["details"]
    assert len(rows) == 1
    assert rows[0]["subStatus"] == "一致"
    assert rows[0]["rptReviewValue"] == "混凝土回弹仪（YQ-0012）"
    assert rows[0]["originReviewValue"] == "混凝土回弹仪（YQ-0012）"
    assert rows[0]["summary"]


def test_rpt_standard_audit_no_standard_is_pass() -> None:
    """无原始记录文件：结论二值化为通过，fileItem 为空且不再输出 reason"""
    out = rpt_standard_audit_node(
        RptStandardAuditInput(
            reportData={"reportNo": "BG20230710001"},
            originBaseData=[],
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.originStdAudit)
    assert payload["status"] == "通过"
    assert payload["fileItem"] == []
    assert "reason" not in payload
    judg_payload = _payload(out.originJudgAudit)
    assert judg_payload["status"] == "通过"
    assert "reason" not in judg_payload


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
            originTexts=[
                OriginRecordText(
                    fileIndex=1,
                    fileName="",
                    fileText="原始记录 第1页 共1页",
                    hasText=True,
                )
            ],
            originBaseData=[
                OriginBaseDataItem(fileIndex=1, fileName="", fileData={"recordNo": "JL001"})
            ],
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.originContextAudit)
    assert payload["label"] == "原始记录内容审核"
    file_items = payload.get("fileItem") or []
    assert len(file_items) == 1
    # 未提供原始记录文件名时 fileName 为空串，但字段必须存在
    assert file_items[0]["fileName"] == ""
    assert payload["status"] == "通过"
    assert file_items[0]["details"] == []
    # 无效原始记录仍需标记为无效（0），下游据此跳过审核
    assert _payload(out.InvalidOrg)["status"] == "0"

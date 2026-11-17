"""仪器有效性审核 reviewContent 名称取值优先级：报告侧名称优先、LIMS 台账名称兜底"""
import json
from typing import Any, Dict, List

from graphs.nodes.lims_fetch_instrument_node import lims_fetch_instrument_node
from graphs.nodes.rpt_instrument_assemble_node import rpt_instrument_assemble_node
from graphs.state import (
    LimsFetchInstrumentInput,
    RptInstrumentAssembleInput,
)


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def _payload(raw: str) -> Dict[str, Any]:
    data = json.loads(raw)
    assert isinstance(data, dict)
    return data


def _monkey_lims(monkeypatch: Any, records: List[Dict[str, Any]], status: str = "ok") -> None:
    """把 LIMS 取数替换为固定台账返回（不发起真实调用）"""
    monkeypatch.setattr(
        "graphs.nodes.lims_fetch_instrument_node.fetch_instruments_detail",
        lambda check_date, equipment_codes, **kwargs: {"status": status, "message": "", "data": records},
    )


def test_assemble_outputs_equipment_list_with_name(monkeypatch: Any) -> None:
    """报告仪器数据组装：除编号外同时输出 equipmentList（编号+名称，去重保序、无编号项忽略）"""
    out = rpt_instrument_assemble_node(
        RptInstrumentAssembleInput(
            reportData={
                "testDate": "2026年1月10日",
                "equipment": [
                    {"name": "微机控制电液伺服万能试验机", "no": "ZDJC-3690"},
                    {"name": "数显游标卡尺", "no": "ZJDC-3738"},
                    {"name": "数显游标卡尺（重复）", "no": "ZJDC-3738"},
                    {"name": "无编号仪器"},
                ],
            }
        ),
        None,
        _DummyRuntime(),
    )
    assert out.equipmentCodes == ["ZDJC-3690", "ZJDC-3738"]
    assert out.equipmentList == [
        {"name": "微机控制电液伺服万能试验机", "no": "ZDJC-3690"},
        {"name": "数显游标卡尺", "no": "ZJDC-3738"},
    ]


def test_report_name_wins_and_ledger_name_noted(monkeypatch: Any) -> None:
    """台账命中且名称不一致：reviewContent 用报告名称，说明列追加「台账名称：XXX」"""
    _monkey_lims(
        monkeypatch,
        [
            {
                "equipmentCode": "ZDJC-3690",
                "equipmentName": "电液伺服万能试验机",
                "measureStatus": "有效",
                "measureValidityDate": "2027-06-25",
            }
        ],
    )
    out = lims_fetch_instrument_node(
        LimsFetchInstrumentInput(
            checkDate="2026-01-10",
            equipmentCodes=["ZDJC-3690"],
            equipmentList=[{"name": "微机控制电液伺服万能试验机", "no": "ZDJC-3690"}],
        ),
        None,
        _DummyRuntime(),
    )
    row = _payload(out.rptDevAudit)["details"][0]
    assert row["reviewContent"] == "微机控制电液伺服万能试验机（ZDJC-3690）"
    assert row["subStatus"] == "有效"
    assert row["validityDate"] == "2027-06-25"
    assert row["summary"] == "该仪器检定有效，检定有效期至 2027-06-25；台账名称：电液伺服万能试验机"


def test_report_name_equal_to_ledger_no_note(monkeypatch: Any) -> None:
    """报告名称与台账名称一致（仅报告名带编号括注）：不追加台账名称"""
    _monkey_lims(
        monkeypatch,
        [{"equipmentCode": "ZDJC-3690", "equipmentName": "万能试验机", "measureStatus": "有效"}],
    )
    out = lims_fetch_instrument_node(
        LimsFetchInstrumentInput(
            checkDate="2026-01-10",
            equipmentCodes=["ZDJC-3690"],
            equipmentList=[{"name": "万能试验机（ZDJC-3690）", "no": "ZDJC-3690"}],
        ),
        None,
        _DummyRuntime(),
    )
    row = _payload(out.rptDevAudit)["details"][0]
    # 报告名称已含编号：不再重复拼接，也不出现双括号
    assert row["reviewContent"] == "万能试验机（ZDJC-3690）"
    assert row["summary"] == "该仪器检定有效（LIMS 台账未提供检定有效期）"


def test_report_name_used_when_lims_missing(monkeypatch: Any) -> None:
    """LIMS 未返回该设备：仍用报告侧名称拼「名称（编号）」，结论/有效期缺失口径不变"""
    _monkey_lims(monkeypatch, [])
    out = lims_fetch_instrument_node(
        LimsFetchInstrumentInput(
            checkDate="2026-01-10",
            equipmentCodes=["ZJDC-3738"],
            equipmentList=[{"name": "数显游标卡尺", "no": "ZJDC-3738"}],
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.rptDevAudit)
    row = payload["details"][0]
    assert row["reviewContent"] == "数显游标卡尺（ZJDC-3738）"
    assert row["subStatus"] == ""
    assert row["validityDate"] == ""
    assert row["summary"] == "LIMS 台账未提供检定状态"
    # 空结论不计入不通过，批次结论仍通过（行为不变）
    assert payload["status"] == "通过"


def test_placeholder_report_name_falls_back_to_ledger(monkeypatch: Any) -> None:
    """报告名称是占位符（-、无、未提供）：视为缺失，用 LIMS 台账名称兜底"""
    _monkey_lims(
        monkeypatch,
        [{"equipmentCode": "ZDJC-3690", "equipmentName": "微机控制电液伺服万能试验机", "measureStatus": "有效"}],
    )
    for placeholder in ("-", "无", "未提供", "null"):
        out = lims_fetch_instrument_node(
            LimsFetchInstrumentInput(
                checkDate="2026-01-10",
                equipmentCodes=["ZDJC-3690"],
                equipmentList=[{"name": placeholder, "no": "ZDJC-3690"}],
            ),
            None,
            _DummyRuntime(),
        )
        row = _payload(out.rptDevAudit)["details"][0]
        assert row["reviewContent"] == "微机控制电液伺服万能试验机（ZDJC-3690）"
        # 报告名称被视为缺失，不做「名称不一致」提示
        assert "台账名称" not in row["summary"]


def test_empty_equipment_list_keeps_legacy_behavior(monkeypatch: Any) -> None:
    """equipmentList 为空（历史数据/直接调用）：退化为仅用台账名称，与旧行为一致"""
    _monkey_lims(
        monkeypatch,
        [{"equipmentCode": "ZDJC-3690", "equipmentName": "微机控制电液伺服万能试验机", "measureStatus": "有效"}],
    )
    out = lims_fetch_instrument_node(
        LimsFetchInstrumentInput(checkDate="2026-01-10", equipmentCodes=["ZDJC-3690"]),
        None,
        _DummyRuntime(),
    )
    row = _payload(out.rptDevAudit)["details"][0]
    assert row["reviewContent"] == "微机控制电液伺服万能试验机（ZDJC-3690）"
    assert row["summary"] == "该仪器检定有效（LIMS 台账未提供检定有效期）"


def test_extra_ledger_record_uses_ledger_name(monkeypatch: Any) -> None:
    """LIMS 多返回、报告清单外的设备：追加行名称仍只能取台账值，且不提示台账名称"""
    _monkey_lims(
        monkeypatch,
        [
            {"equipmentCode": "YQ-0012", "equipmentName": "混凝土回弹仪", "measureStatus": "有效"},
            {"equipmentCode": "YQ-0088", "equipmentName": "压力试验机", "measureStatus": "有效"},
        ],
    )
    out = lims_fetch_instrument_node(
        LimsFetchInstrumentInput(
            checkDate="2026-01-10",
            equipmentCodes=["YQ-0012"],
            equipmentList=[{"name": "回弹仪", "no": "YQ-0012"}],
        ),
        None,
        _DummyRuntime(),
    )
    details = _payload(out.rptDevAudit)["details"]
    assert [item["index"] for item in details] == [1, 2]
    assert details[0]["reviewContent"] == "回弹仪（YQ-0012）"
    assert details[0]["summary"] == "该仪器检定有效（LIMS 台账未提供检定有效期）；台账名称：混凝土回弹仪"
    assert details[1]["reviewContent"] == "压力试验机（YQ-0088）"
    assert "台账名称" not in details[1]["summary"]

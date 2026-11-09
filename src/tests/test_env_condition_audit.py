"""原始记录环境条件（温湿度）审核：区间解析、判定口径与最差口径"""
import json
from typing import Any, Dict, List

import pytest

from graphs.state import OriginRecordText, RecordCrosscheckInput
from graphs.nodes import record_crosscheck_node as rcc_module
from graphs.nodes._file_item import build_grouped_result
from graphs.nodes.record_crosscheck_node import record_crosscheck_node
from graphs.nodes._env_audit import build_tep_details, env_audit_parts
from tools.env_condition_extract import (
    MATCH_BAD,
    MATCH_OK,
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_PENDING,
    finalize_item,
    parse_limits,
)


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def test_parse_limits_variants() -> None:
    """标准要求原文的区间解析：正负偏差、区间、单侧限值、单一数值不判定"""
    assert parse_limits("20±2℃") == (18.0, 22.0)
    assert parse_limits("25℃±3℃") == (22.0, 28.0)
    assert parse_limits("温度 20℃~24℃") == (20.0, 24.0)
    assert parse_limits("（20～24）℃") == (20.0, 24.0)
    assert parse_limits("50±10%RH") == (40.0, 60.0)
    assert parse_limits("相对湿度不大于 80%") == (None, 80.0)
    assert parse_limits("相对湿度不低于 45%") == (45.0, None)
    # 标准编号中的连字符不能被当成区间
    assert parse_limits("GB/T 1234-2020") == (None, None)
    # 只有单一数值且无允许偏差时不做判断
    assert parse_limits("20℃") == (None, None)
    assert parse_limits("") == (None, None)


def test_finalize_item_pass_and_worst_case() -> None:
    """多时段记录取最差：任一时点越界即不通过，并回填越界值"""
    item = finalize_item(
        {
            "file_name": "原始记录A.pdf",
            "standard_source": "GB/T 1234-2020 第 5.2 条",
            "temp_required": "20±2℃",
            "humidity_required": "50±10%RH",
            "records": [
                {"temp_actual": 21.0, "humidity_actual": 52},
                {"temp_actual": 24.6, "humidity_actual": 48},
            ],
        },
        "原始记录A.pdf",
    )
    assert item["status"] == STATUS_FAIL
    assert item["temp_match"] == MATCH_BAD
    assert item["temp_actual"] == pytest.approx(24.6)
    assert item["temp_lower_limit"] == pytest.approx(18.0)
    assert item["temp_upper_limit"] == pytest.approx(22.0)
    assert item["humidity_match"] == MATCH_OK
    assert item["humidity_summary"] is None
    assert item["temp_summary"] and "24.6" in str(item["temp_summary"])

    ok_item = finalize_item(
        {
            "file_name": "原始记录B.pdf",
            "standard_source": "GB/T 1234-2020 第 5.2 条",
            "temp_required": "20±2℃",
            "humidity_required": "50±10%RH",
            "records": [{"temp_actual": 21.0, "humidity_actual": 52}],
        },
        "原始记录B.pdf",
    )
    assert ok_item["status"] == STATUS_PASS
    assert ok_item["temp_summary"] is None and ok_item["humidity_summary"] is None


def test_finalize_item_missing_value_or_requirement_is_pending() -> None:
    """取不到实际值或标准要求时不做判断：match 为 None，结论需确认"""
    no_record = finalize_item(
        {"file_name": "C.pdf", "temp_required": "20±2℃", "humidity_required": "50±10%RH", "records": []},
        "C.pdf",
    )
    assert no_record["status"] == STATUS_PENDING
    assert no_record["temp_match"] is None and no_record["humidity_match"] is None
    assert "不进行判断" in str(no_record["temp_summary"])

    no_standard = finalize_item(
        {
            "file_name": "D.pdf",
            "standard_source": "GB/T 1234-2020（未标注温湿度条款）",
            "temp_required": "",
            "humidity_required": "",
            "records": [{"temp_actual": 23.0, "humidity_actual": 60}],
        },
        "D.pdf",
    )
    assert no_standard["status"] == STATUS_PENDING
    assert no_standard["temp_match"] is None and no_standard["humidity_match"] is None
    assert no_standard["temp_actual"] == pytest.approx(23.0)


def test_env_audit_parts_aggregation() -> None:
    """问题清单/待确认清单/维度状态聚合（fileItem 分组形态）"""
    fail_item: Dict[str, Any] = finalize_item(
        {
            "file_name": "A.pdf",
            "temp_required": "20±2℃",
            "humidity_required": "50±10%RH",
            "records": [{"temp_actual": 30.0, "humidity_actual": 50}],
        },
        "A.pdf",
    )
    no_data_item: Dict[str, Any] = finalize_item({"file_name": "B.pdf", "records": []}, "B.pdf")
    payload: str = build_grouped_result(
        "温湿度逻辑性审核",
        [
            {
                "fileIndex": 1,
                "fileName": "A.pdf",
                "itemStatus": STATUS_FAIL,
                "details": build_tep_details(fail_item),
            },
            {
                "fileIndex": 2,
                "fileName": "B.pdf",
                # 取不到实测值/标准要求：按通过处理
                "itemStatus": STATUS_PASS,
                "details": build_tep_details(no_data_item),
            },
        ],
    )
    issues, pending, status = env_audit_parts(payload)
    assert status == STATUS_FAIL
    assert any("温度" in item and "A.pdf" in item for item in issues)
    # 结论只有 通过/不通过，待确认清单恒为空
    assert pending == []
    assert env_audit_parts([]) == ([], [], "")
    assert env_audit_parts("") == ([], [], "")
    # 全部文件取不到数据 → 维度状态为通过
    pass_payload: str = build_grouped_result(
        "温湿度逻辑性审核",
        [
            {
                "fileIndex": 1,
                "fileName": "B.pdf",
                "itemStatus": STATUS_PASS,
                "details": build_tep_details(no_data_item),
            }
        ],
    )
    assert env_audit_parts(pass_payload) == ([], [], STATUS_PASS)


def test_record_crosscheck_outputs_origin_tep_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """温湿度逻辑审核节点只输出 originTepAudit（fileItem 分组 JSON），原文经 originTexts 下发"""
    extracted: List[Dict[str, Any]] = [
        finalize_item(
            {
                "file_name": "原始记录A.pdf",
                "standard_source": "GB/T 1234-2020 第 5.2 条",
                "temp_required": "20±2℃",
                "humidity_required": "50±10%RH",
                "records": [{"temp_actual": 21.0, "humidity_actual": 55}],
            },
            "原始记录A.pdf",
        )
    ]

    def _fake_extract(*args: Any, **kwargs: Any) -> List[Dict[str, Any]]:
        return extracted

    monkeypatch.setattr(rcc_module, "extract_env_items", _fake_extract)

    out = record_crosscheck_node(
        RecordCrosscheckInput(
            reportData={},
            originTexts=[
                OriginRecordText(
                    fileIndex=1,
                    fileName="原始记录A.pdf",
                    fileText="环境条件：温度 21℃ 湿度 55%RH",
                    hasText=True,
                )
            ],
        ),
        None,
        _DummyRuntime(),
    )
    payload: Dict[str, Any] = json.loads(out.originTepAudit)
    assert payload["label"] == "温湿度逻辑性审核"
    assert payload["status"] == STATUS_PASS
    file_items: List[Dict[str, Any]] = payload["fileItem"]
    assert len(file_items) == 1
    assert file_items[0]["fileIndex"] == 1
    assert file_items[0]["fileName"] == "原始记录A.pdf"
    assert file_items[0]["itemStatus"] == STATUS_PASS
    details: List[Dict[str, Any]] = file_items[0]["details"]
    assert len(details) == 2
    # 温度项
    assert details[0]["index"] == 1
    assert details[0]["subStatus"] == STATUS_PASS
    assert "21" in str(details[0]["tempActual"])
    assert details[0]["tempRequired"] == "20±2℃"
    assert "温度" in str(details[0]["summary"])
    # 湿度项
    assert details[1]["index"] == 2
    assert details[1]["subStatus"] == STATUS_PASS
    assert "55" in str(details[1]["tempActual"])
    assert details[1]["tempRequired"] == "50±10%RH"
    assert "湿度" in str(details[1]["summary"])


def test_build_tep_details_no_data_is_pass() -> None:
    """取不到实测值或标准要求：subStatus=通过，tempActual/tempRequired 为空串，summary 说明原因"""
    item: Dict[str, Any] = finalize_item({"file_name": "B.pdf", "records": []}, "B.pdf")
    details: List[Dict[str, Any]] = build_tep_details(item)
    assert len(details) == 2
    for detail in details:
        assert detail["subStatus"] == STATUS_PASS
        assert detail["tempActual"] == ""
        assert detail["tempRequired"] == ""
        assert "通过" in str(detail["summary"])


def test_build_tep_details_value_carries_unit() -> None:
    """tempActual/tempRequired 只放带单位的数值，不放其它文字"""
    item: Dict[str, Any] = finalize_item(
        {
            "file_name": "A.pdf",
            "temp_required": "20±2℃",
            "humidity_required": "50±10%RH",
            "records": [{"temp_actual": 21.0, "humidity_actual": 55}],
        },
        "A.pdf",
    )
    details: List[Dict[str, Any]] = build_tep_details(item)
    assert details[0]["tempActual"] == "21℃"
    assert details[0]["tempRequired"] == "20±2℃"
    assert details[0]["subStatus"] == STATUS_PASS
    assert details[1]["tempActual"] == "55%RH"
    assert details[1]["tempRequired"] == "50±10%RH"
    assert details[1]["subStatus"] == STATUS_PASS

"""原始记录仪器一致性审核：以原始记录为主侧、逐份独立、文件内去重、报告多出不判定"""
import json
from typing import Any, Dict

from graphs.nodes.rpt_instrument_audit_node import rpt_instrument_audit_node
from graphs.state import OriginBaseDataItem, RptInstrumentAuditInput


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def _payload(raw: str) -> Dict[str, Any]:
    data = json.loads(raw)
    assert isinstance(data, dict)
    return data


def _audit(report_equipment: list, items: list) -> Dict[str, Any]:
    out = rpt_instrument_audit_node(
        RptInstrumentAuditInput(
            reportData={"equipment": report_equipment, "testDate": "2023-07-15"},
            originBaseData=items,
        ),
        None,
        _DummyRuntime(),
    )
    return _payload(out.originDevAudit)


def _file(index: int, equipment: list, valid: bool = True, field_state: Dict[str, str] | None = None) -> OriginBaseDataItem:
    file_data: Dict[str, Any] = {"equipment": equipment}
    if field_state is not None:
        file_data["fieldState"] = field_state
    return OriginBaseDataItem(
        fileIndex=index,
        fileName=f"原始记录{index}.docx",
        fileData=file_data,
        valid=valid,
        validReason="" if valid else "无可读正文",
    )


REPORT_DEVICES: list = [
    {"no": "ZDJC-4544", "name": "水泥净浆搅拌机"},
    {"no": "ZDJC-4545", "name": "雷氏夹测定仪"},
    {"no": "ZDJC-4550", "name": "水泥胶砂搅拌机"},
]


def test_report_only_devices_are_ignored() -> None:
    """报告 3 台、原始记录只登记 1 台且一致：通过，只输出 1 条一致，报告多出的不出现"""
    payload = _audit(
        REPORT_DEVICES,
        [_file(1, [{"no": "ZDJC-4544", "name": "水泥净浆搅拌机"}])],
    )
    assert payload["status"] == "通过"
    item = payload["fileItem"][0]
    assert item["itemStatus"] == "通过"
    rows = item["details"]
    assert len(rows) == 1
    assert rows[0]["subStatus"] == "一致"
    assert rows[0]["originReviewValue"] == "水泥净浆搅拌机（ZDJC-4544）"
    assert "ZDJC-4545" not in json.dumps(payload, ensure_ascii=False)
    assert "ZDJC-4550" not in json.dumps(payload, ensure_ascii=False)


def test_empty_record_is_pass() -> None:
    """原始记录侧没有仪器：按通过处理并产出说明行，不因报告有仪器而报不一致"""
    payload = _audit(REPORT_DEVICES, [_file(1, [])])
    assert payload["status"] == "通过"
    item = payload["fileItem"][0]
    assert item["itemStatus"] == "通过"
    rows = item["details"]
    assert len(rows) == 1
    assert rows[0]["subStatus"] == "一致"
    assert "无仪器栏位，未参与比对" in rows[0]["summary"]


def test_empty_record_but_field_had_value_hints_manual_review() -> None:
    """原文有仪器栏位但没抽到：待确认，提示人工复核"""
    payload = _audit(
        REPORT_DEVICES,
        [_file(1, [], field_state={"equipment": "value"})],
    )
    assert payload["status"] == "待确认"
    assert "未抽取到仪器数据" in payload["fileItem"][0]["details"][0]["summary"]


def test_empty_record_and_empty_report_is_pass() -> None:
    """两侧都没有仪器数据：通过处理并产出说明行"""
    payload = _audit([], [_file(1, [])])
    assert payload["status"] == "通过"
    assert "无仪器栏位，未参与比对" in payload["fileItem"][0]["details"][0]["summary"]


def test_record_device_missing_in_report_is_diff() -> None:
    """原始记录登记了报告中没有的仪器：不一致，且报告侧值为空"""
    payload = _audit(
        REPORT_DEVICES,
        [_file(1, [{"no": "ZDJC-9999", "name": "压力试验机"}])],
    )
    assert payload["status"] == "不通过"
    rows = payload["fileItem"][0]["details"]
    assert len(rows) == 1
    assert rows[0]["subStatus"] == "不一致"
    assert rows[0]["originReviewValue"] == "压力试验机（ZDJC-9999）"
    assert rows[0]["rptReviewValue"] == ""
    assert "报告中未登记该仪器" in rows[0]["summary"]


def test_same_code_different_name_is_diff() -> None:
    """同编号名称不同（简称/型号混写）：一律不一致"""
    payload = _audit(
        REPORT_DEVICES,
        [_file(1, [{"no": "ZDJC-4544", "name": "水泥净浆搅拌机（数显）"}])],
    )
    assert payload["status"] == "不通过"
    row = payload["fileItem"][0]["details"][0]
    assert row["subStatus"] == "不一致"
    assert "名称不一致" in row["summary"]


def test_record_without_code_name_hit_is_pending() -> None:
    """原始记录未写编号、名称与报告一致：名称命中但无法核编号，判待确认"""
    payload = _audit(
        REPORT_DEVICES,
        [_file(1, [{"name": "雷氏夹测定仪"}])],
    )
    assert payload["status"] == "待确认"
    assert "未填写仪器编号" in payload["fileItem"][0]["details"][0]["summary"]


def test_record_without_code_name_miss_is_diff() -> None:
    """原始记录未写编号且报告无同名仪器：不一致"""
    payload = _audit(
        REPORT_DEVICES,
        [_file(1, [{"name": "沸煮箱"}])],
    )
    assert payload["status"] == "不通过"
    assert "未登记该仪器" in payload["fileItem"][0]["details"][0]["summary"]


def test_duplicate_device_is_deduped_within_file() -> None:
    """单份文件内同一台仪器重复登记：只出 1 条明细"""
    payload = _audit(
        REPORT_DEVICES,
        [
            _file(
                1,
                [
                    {"no": "ZDJC-4544", "name": "水泥净浆搅拌机"},
                    {"no": "ZDJC-4544", "name": "水泥净浆搅拌机"},
                    {"no": " zdjc-4544 ", "name": "水泥净浆搅拌机"},
                ],
            )
        ],
    )
    assert payload["status"] == "通过"
    rows = payload["fileItem"][0]["details"]
    assert len(rows) == 1
    assert rows[0]["originReviewValue"] == "水泥净浆搅拌机（ZDJC-4544）"


def test_same_device_across_files_is_not_deduped() -> None:
    """跨文件不去重：同一台仪器出现在 3 份文件 → 每份各 1 条、各自通过（报告侧不被消耗）"""
    payload = _audit(
        REPORT_DEVICES,
        [
            _file(1, [{"no": "ZDJC-4544", "name": "水泥净浆搅拌机"}]),
            _file(2, [{"no": "ZDJC-4544", "name": "水泥净浆搅拌机"}]),
            _file(3, [{"no": "ZDJC-4544", "name": "水泥净浆搅拌机"}]),
        ],
    )
    assert payload["status"] == "通过"
    items = payload["fileItem"]
    assert [item["fileIndex"] for item in items] == [1, 2, 3]
    for item in items:
        assert item["itemStatus"] == "通过"
        assert len(item["details"]) == 1


def test_files_are_independent() -> None:
    """逐份独立：一份命中、一份未命中，互不影响"""
    payload = _audit(
        REPORT_DEVICES,
        [
            _file(1, [{"no": "ZDJC-4544", "name": "水泥净浆搅拌机"}]),
            _file(2, [{"no": "ZDJC-1234", "name": "电子天平"}]),
        ],
    )
    assert payload["status"] == "不通过"
    first, second = payload["fileItem"]
    assert first["itemStatus"] == "通过"
    assert second["itemStatus"] == "不通过"


def test_invalid_file_kept_with_note() -> None:
    """无效原始记录文件不再静默消失：保留说明行（不参与状态计算）"""
    payload = _audit(
        REPORT_DEVICES,
        [_file(1, [{"no": "ZDJC-1234", "name": "电子天平"}], valid=False)],
    )
    items = payload["fileItem"]
    assert len(items) == 1
    assert items[0]["itemStatus"] == ""
    assert "未执行仪器一致性审核" in items[0]["details"][0]["summary"]
    assert payload["status"] == "待确认"


def test_report_name_missing_keeps_code_only_pass() -> None:
    """报告侧同编号未写名称：只核编号，按一致处理"""
    payload = _audit(
        [{"no": "ZDJC-4544", "name": ""}],
        [_file(1, [{"no": "ZDJC-4544", "name": "水泥净浆搅拌机"}])],
    )
    assert payload["status"] == "通过"

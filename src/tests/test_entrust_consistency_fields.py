"""委托单基础信息一致性审核：7 个基础信息字段三方比对规则单测（details 契约）"""
import json
from typing import Any, Dict, List, Optional

from graphs.state import EntrustConsistencyInput, OriginBaseDataItem
from graphs.nodes.entrust_consistency_node import entrust_consistency_node

_BASIC_FIELDS = {
    "工程名称",
    "委托单位",
    "建设单位",
    "施工单位",
    "监理单位",
    "检测项目",
    "检测参数",
}
# 已迁至「委托单样品信息一致性审核」的字段，不应再出现在本节点的 details 中
_MIGRATED_SAMPLE_FIELDS = {
    "样品名称",
    "样品等级",
    "样品数量",
    "出厂日期",
    "批号",
    "代表部位",
    "样品状态",
    "生产单位",
    "规格型号",
    "龄期",
}


class _DummyRuntime:
    context = None


def _call(
    report: Dict[str, Any],
    entrust: Dict[str, Any],
    origins: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """调用节点并返回解析后的 entrustAudit（顶层 label/status/details）"""
    origin_items = [
        OriginBaseDataItem(fileIndex=index + 1, fileName=f"origin_{index + 1}.pdf", fileData=data)
        for index, data in enumerate(origins if origins is not None else [])
    ]
    out = entrust_consistency_node(
        EntrustConsistencyInput(reportData=report, entrustData=entrust, originBaseData=origin_items),
        None,  # type: ignore[arg-type]
        _DummyRuntime(),  # type: ignore[arg-type]
    )
    payload: Any = json.loads(out.entrustAudit)
    assert isinstance(payload, dict)
    return payload


def _run(report: Dict[str, Any], origin: Dict[str, Any], entrust: Dict[str, Any]) -> Dict[str, Any]:
    """单份原始记录场景"""
    return _call(report, entrust, [origin])


def _by_content(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    details = payload.get("details")
    rows: List[Dict[str, Any]] = [row for row in details if isinstance(row, dict)] if isinstance(details, list) else []
    return {str(row.get("reviewContent", "")): row for row in rows}


def test_contract_shape() -> None:
    """契约：只有 label/status/details，字段齐全，无旧结构残留，且只含 7 个基础信息字段"""
    payload = _run({"engName": "XX工程"}, {"engName": "XX工程"}, {"engNameNew": "XX工程"})
    assert set(payload.keys()) == {"label", "status", "details"}
    assert payload["label"] == "委托单基础信息一致性审核"
    assert payload["status"] in ("通过", "不通过")
    details = payload["details"]
    assert isinstance(details, list) and details
    for position, row in enumerate(details, start=1):
        assert row["index"] == position
        assert set(row.keys()) == {
            "index",
            "reviewContent",
            "rptReviewValue",
            "originReviewValue",
            "entrustReviewValue",
            "subStatus",
            "summary",
        }
        assert row["subStatus"] in ("一致", "不一致")
        assert row["summary"]
        assert row["reviewContent"] in _BASIC_FIELDS
    for legacy_key in ("comparisons", "fileItem", "matched", "reason", "skippedFields"):
        assert legacy_key not in payload


def test_sample_fields_migrated_out() -> None:
    """样品信息 10 字段已迁出：即使三方都提供，也不在本节点 details 中出现"""
    payload = _run(
        {
            "engName": "XX工程",
            "sampleName": "混凝土",
            "sampleLevel": "C30",
            "sampleAmount": "3",
            "factoryDate": "2026-01-01",
            "batchNo": "B001",
            "representativeParts": "一层柱",
            "sampleShape": "无缺棱掉角",
            "manufacturer": "某搅拌站",
            "specificationModel": "100×100×100",
            "agePeriod": "28d",
        },
        {"engName": "XX工程", "sampleName": "混凝土"},
        {"engNameNew": "XX工程", "sampleName": "混凝土"},
    )
    rows = _by_content(payload)
    assert set(rows) <= _BASIC_FIELDS
    assert not (_MIGRATED_SAMPLE_FIELDS & set(rows))
    assert payload["status"] == "通过"


def test_three_sides_same_value_passes() -> None:
    """三方都有且取值一致 → 一致、整体通过；原始记录侧取值带文件名"""
    payload = _run(
        {"engName": "XX工程", "archivesName": [{"name": "抗压强度"}]},
        {"engName": "XX工程", "archivesName": [{"name": "抗压强度"}]},
        {"engNameNew": "XX工程", "parName": "抗压强度"},
    )
    rows = _by_content(payload)
    assert rows["工程名称"]["subStatus"] == "一致"
    assert rows["检测项目"]["subStatus"] == "一致"
    assert payload["status"] == "通过"
    assert "origin_1.pdf" in rows["工程名称"]["originReviewValue"]


def test_single_side_field_missing_others_is_inconsistent() -> None:
    """只有委托单有该字段、其余两份没有 → 不一致"""
    payload = _run(
        {"engName": "XX工程"},
        {"engName": "XX工程"},
        {"engNameNew": "XX工程", "buildUnit": "建设单位A"},
    )
    rows = _by_content(payload)
    assert rows["建设单位"]["subStatus"] == "不一致"
    assert "报告、原始记录未提取到" in rows["建设单位"]["summary"]
    assert rows["建设单位"]["rptReviewValue"] == "未提取到"
    assert payload["status"] == "不通过"


def test_slash_means_missing_but_empty_string_means_present() -> None:
    """/ 视为没有数据；空字符串视为有数据（三方空串一致、遇 / 即不一致）"""
    payload = _run(
        {"engName": "XX工程", "entrustUnit": ""},
        {"engName": "XX工程", "entrustUnit": "/"},
        {"engNameNew": "XX工程", "entrustUnit": ""},
    )
    rows = _by_content(payload)
    assert rows["委托单位"]["subStatus"] == "不一致"


def test_values_differ_is_inconsistent() -> None:
    """三方都有但取值不同 → 不一致，并给出三方原文取值"""
    payload = _run(
        {"engName": "XX工程"},
        {"engName": "YY工程"},
        {"engNameNew": "XX工程"},
    )
    rows = _by_content(payload)
    assert rows["工程名称"]["subStatus"] == "不一致"
    assert "报告「XX工程」" in rows["工程名称"]["summary"]


def test_all_sides_missing_field_is_skipped() -> None:
    """三方数据都在但都没有的字段不审核：不出现在 details"""
    payload = _run({"engName": "XX工程"}, {"engName": "XX工程"}, {"engNameNew": "XX工程"})
    rows = _by_content(payload)
    assert "监理单位" not in rows
    assert "批号" not in rows
    assert payload["status"] == "通过"


def test_entrust_missing_marks_file_not_exist_and_passes() -> None:
    """委托单结构化数据为空：子项取值写「委托单文件不存在」，按一致处理、整体通过"""
    payload = _run({"engName": "XX工程"}, {"engName": "XX工程"}, {})
    rows = _by_content(payload)
    assert payload["status"] == "通过"
    assert all(row["subStatus"] == "一致" for row in rows.values())
    assert all(row["entrustReviewValue"] == "委托单文件不存在" for row in rows.values())
    assert "委托单文件不存在" in rows["工程名称"]["summary"]


def test_report_missing_marks_file_not_exist_and_passes() -> None:
    """报告结构化数据为空：子项取值写「报告文件不存在」，按一致处理"""
    payload = _run({}, {"engName": "XX工程"}, {"engNameNew": "XX工程"})
    rows = _by_content(payload)
    assert payload["status"] == "通过"
    assert all(row["rptReviewValue"] == "报告文件不存在" for row in rows.values())
    assert all(row["subStatus"] == "一致" for row in rows.values())


def test_no_origin_files_marks_not_exist() -> None:
    """无原始记录入参：原始记录侧写「原始记录文件不存在」，按一致处理"""
    payload = _call({"engName": "XX工程"}, {"engNameNew": "XX工程"}, None)
    rows = _by_content(payload)
    assert payload["status"] == "通过"
    assert rows["工程名称"]["originReviewValue"] == "原始记录文件不存在"


def test_multiple_origin_files_flatten_details() -> None:
    """多份原始记录：details 平铺，originReviewValue 带各自文件名，index 连续"""
    payload = _call(
        {"engName": "XX工程"},
        {"engNameNew": "XX工程"},
        [{"engName": "XX工程"}, {"engName": "YY工程"}],
    )
    details: List[Dict[str, Any]] = payload["details"]
    rows = [row for row in details if row["reviewContent"] == "工程名称"]
    assert len(rows) == 2
    assert "origin_1.pdf" in rows[0]["originReviewValue"]
    assert "origin_2.pdf" in rows[1]["originReviewValue"]
    assert rows[0]["subStatus"] == "一致"
    assert rows[1]["subStatus"] == "不一致"
    assert payload["status"] == "不通过"
    assert [row["index"] for row in details] == list(range(1, len(details) + 1))


def test_origin_file_without_data_marks_not_exist() -> None:
    """某份原始记录文件无数据：该侧取值写「原始记录文件不存在（文件名）」并按一致处理"""
    payload = _call({"engName": "XX工程"}, {"engNameNew": "XX工程"}, [{}])
    rows = _by_content(payload)
    assert rows["工程名称"]["originReviewValue"] == "原始记录文件不存在（origin_1.pdf）"
    assert rows["工程名称"]["subStatus"] == "一致"

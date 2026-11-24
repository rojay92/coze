"""委托单样品信息一致性审核：10 个样品信息字段三方逐份比对规则单测（entrustSampleAudit 契约）"""
import json
from typing import Any, Dict, List, Optional

from graphs.state import OriginBaseDataItem, StageMultiEntrustSyncInput
from graphs.nodes.stage_multi_entrust_sync_node import stage_multi_entrust_sync_node

_SAMPLE_FIELDS = {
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
# 字段比对顺序（与节点常量一致）
_SAMPLE_FIELD_ORDER = (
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
)
_BASIC_FIELDS = {
    "工程名称",
    "委托单位",
    "建设单位",
    "施工单位",
    "监理单位",
    "检测项目",
    "检测参数",
}

# 三方齐全且一致的样品信息数据
_FULL_REPORT: Dict[str, Any] = {
    "sampleName": "C30混凝土",
    "sampleLevel": "C30",
    "sampleAmount": "3",
    "factoryDate": "2026-06-01",
    "batchNo": "B20260601",
    "representativeParts": "一层柱",
    "sampleShape": "无缺棱掉角",
    "manufacturer": "某搅拌站",
    "specificationModel": "100×100×100",
    "agePeriod": "28d",
}
_FULL_ORIGIN: Dict[str, Any] = {
    "sample": [{"sampleName": "C30混凝土", "sampleLevel": "C30", "sampleAmount": "3"}],
    "factoryDate": "2026-06-01",
    "batchNo": "B20260601",
    "representativeParts": "一层柱",
    "sampleShape": "无缺棱掉角",
    "manufacturer": "某搅拌站",
    "specificationModel": "100×100×100",
    "agePeriod": "28d",
}
_FULL_ENTRUST: Dict[str, Any] = {
    "sampleName": "C30混凝土",
    "productQualityLevel": "C30",
    "sampleAmount": "3",
    "factoryDate": "2026-06-01",
    "batchEntrance": "B20260601",
    "representativeParts": "一层柱",
    "sampleShape": "无缺棱掉角",
    "manufacturer": "某搅拌站",
    "specificationModel": "100×100×100",
    "agePeriod": "28d",
}


class _DummyRuntime:
    context = None


def _call(
    report: Dict[str, Any],
    entrust: Dict[str, Any],
    origins: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """调用节点并返回解析后的 entrustSampleAudit（顶层 label/status/details）"""
    origin_items = [
        OriginBaseDataItem(fileIndex=index + 1, fileName=f"origin_{index + 1}.pdf", fileData=data)
        for index, data in enumerate(origins if origins is not None else [])
    ]
    out = stage_multi_entrust_sync_node(
        StageMultiEntrustSyncInput(reportData=report, entrustData=entrust, originBaseData=origin_items),
        None,  # type: ignore[arg-type]
        _DummyRuntime(),  # type: ignore[arg-type]
    )
    payload: Any = json.loads(out.entrustSampleAudit)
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
    """契约：label/status/details，条目字段齐全，且只含 10 个样品信息字段"""
    payload = _run(_FULL_REPORT, _FULL_ORIGIN, _FULL_ENTRUST)
    assert set(payload.keys()) == {"label", "status", "details"}
    assert payload["label"] == "委托单样品信息一致性审核"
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
        assert row["reviewContent"] in _SAMPLE_FIELDS
    for legacy_key in ("comparisons", "fileItem", "matched", "reason", "skippedFields"):
        assert legacy_key not in payload


def test_ten_sample_fields_all_consistent() -> None:
    """10 个样品字段三方齐全且一致 → 10 条明细全通过，不含基础信息字段"""
    payload = _run(_FULL_REPORT, _FULL_ORIGIN, _FULL_ENTRUST)
    rows = _by_content(payload)
    assert set(rows) == _SAMPLE_FIELDS
    assert len(payload["details"]) == 10
    assert all(row["subStatus"] == "一致" for row in rows.values())
    assert payload["status"] == "通过"
    assert not (_BASIC_FIELDS & set(rows))


def test_origin_value_carries_file_name() -> None:
    """原始记录侧取值统一带「（文件名）」"""
    payload = _run(_FULL_REPORT, _FULL_ORIGIN, _FULL_ENTRUST)
    rows = _by_content(payload)
    assert rows["样品名称"]["originReviewValue"] == "C30混凝土（origin_1.pdf）"
    assert "origin_1.pdf" in rows["龄期"]["originReviewValue"]


def test_multiple_origin_files_flatten_fields() -> None:
    """多份原始记录：details = 份数 × 10 字段，index 连续，文件名逐份区分"""
    second_origin: Dict[str, Any] = dict(_FULL_ORIGIN)
    # 原始记录侧「样品等级」优先取 sample.sampleLevel（数组自动展开），故改嵌套值
    second_origin["sample"] = [{"sampleName": "C30混凝土", "sampleLevel": "C35", "sampleAmount": "3"}]
    payload = _call(_FULL_REPORT, _FULL_ENTRUST, [_FULL_ORIGIN, second_origin, _FULL_ORIGIN])
    details: List[Dict[str, Any]] = payload["details"]
    assert len(details) == 30
    assert [row["index"] for row in details] == list(range(1, 31))
    # 每份各 10 条，顺序为「文件外层 × 字段内层」
    assert [row["reviewContent"] for row in details[:10]] == list(_SAMPLE_FIELD_ORDER)
    sample_rows = [row for row in details if row["reviewContent"] == "样品等级"]
    assert len(sample_rows) == 3
    assert "origin_1.pdf" in sample_rows[0]["originReviewValue"]
    assert "origin_2.pdf" in sample_rows[1]["originReviewValue"]
    assert "origin_3.pdf" in sample_rows[2]["originReviewValue"]
    assert sample_rows[0]["subStatus"] == "一致"
    assert sample_rows[1]["subStatus"] == "不一致"
    assert payload["status"] == "不通过"


def test_field_level_missing_is_inconsistent() -> None:
    """某侧有数据但缺该字段 → 「未提取到」判不一致"""
    report = dict(_FULL_REPORT)
    report.pop("batchNo")
    payload = _run(report, _FULL_ORIGIN, _FULL_ENTRUST)
    rows = _by_content(payload)
    assert rows["批号"]["rptReviewValue"] == "未提取到"
    assert rows["批号"]["subStatus"] == "不一致"
    assert "报告未提取到「批号」数据" in rows["批号"]["summary"]
    assert payload["status"] == "不通过"


def test_values_differ_is_inconsistent() -> None:
    """三方都有但取值不同 → 不一致，给出三方原文取值"""
    entrust = dict(_FULL_ENTRUST)
    entrust["sampleAmount"] = "5"
    payload = _run(_FULL_REPORT, _FULL_ORIGIN, entrust)
    rows = _by_content(payload)
    assert rows["样品数量"]["subStatus"] == "不一致"
    assert "委托单「5」" in rows["样品数量"]["summary"]
    assert payload["status"] == "不通过"


def test_all_sides_missing_field_is_skipped() -> None:
    """三方数据都在但都没有的字段不审核：不出现在 details"""
    payload = _run({"sampleName": "C30混凝土"}, {"sampleName": "C30混凝土"}, {"sampleName": "C30混凝土"})
    rows = _by_content(payload)
    assert set(rows) == {"样品名称"}
    assert payload["status"] == "通过"


def test_report_missing_marks_file_not_exist_and_passes() -> None:
    """报告结构化数据为空：取值写「报告文件不存在」，按一致处理"""
    payload = _run({}, _FULL_ORIGIN, _FULL_ENTRUST)
    rows = _by_content(payload)
    assert payload["status"] == "通过"
    assert all(row["rptReviewValue"] == "报告文件不存在" for row in rows.values())
    assert all(row["subStatus"] == "一致" for row in rows.values())


def test_entrust_missing_marks_file_not_exist_and_passes() -> None:
    """委托单结构化数据为空：取值写「委托单文件不存在」，按一致处理"""
    payload = _run(_FULL_REPORT, _FULL_ORIGIN, {})
    rows = _by_content(payload)
    assert payload["status"] == "通过"
    assert all(row["entrustReviewValue"] == "委托单文件不存在" for row in rows.values())
    assert all(row["subStatus"] == "一致" for row in rows.values())


def test_origin_missing_still_compares_once() -> None:
    """无原始记录入参：仍产出 10 条，原始记录侧写「原始记录文件不存在」并按一致处理"""
    payload = _call(_FULL_REPORT, _FULL_ENTRUST, None)
    rows = _by_content(payload)
    assert len(payload["details"]) == 10
    assert payload["status"] == "通过"
    assert rows["样品名称"]["originReviewValue"] == "原始记录文件不存在"
    assert all(row["subStatus"] == "一致" for row in rows.values())


def test_origin_file_without_data_marks_not_exist() -> None:
    """某份原始记录文件无数据：该侧取值写「原始记录文件不存在（文件名）」并按一致处理"""
    payload = _call(_FULL_REPORT, _FULL_ENTRUST, [{}])
    rows = _by_content(payload)
    assert rows["样品名称"]["originReviewValue"] == "原始记录文件不存在（origin_1.pdf）"
    assert rows["样品名称"]["subStatus"] == "一致"


def test_summary_audit_registers_sample_dimension() -> None:
    """汇总节点注册第 14 个子维度「委托单样品信息一致性审核」，并复用 crosscheck 解析"""
    from graphs.nodes import summary_audit_node as summary_mod

    assert summary_mod.DIM_ENTRUST_SAMPLE == "委托单样品信息一致性审核"
    assert summary_mod._OUTPUT_LABELS["entrustSampleAudit"] == "委托单样品信息一致性审核"
    assert summary_mod.DIM_ENTRUST_SAMPLE != summary_mod.DIM_ENTRUST


def test_summary_audit_counts_sample_issues() -> None:
    """样品维度解析：不一致子项进入问题清单，全部一致时无问题"""
    from graphs.nodes import summary_audit_node as summary_mod

    bad = {
        "label": "委托单样品信息一致性审核",
        "status": "不通过",
        "details": [
            {
                "index": 1,
                "reviewContent": "样品等级",
                "rptReviewValue": "C30",
                "originReviewValue": "C30（origin_1.pdf）",
                "entrustReviewValue": "C25",
                "subStatus": "不一致",
                "summary": "三方取值不一致：报告「C30」、原始记录「C30（origin_1.pdf）」、委托单「C25」",
            }
        ],
    }
    parsed = summary_mod._parse_crosscheck_audit(json.dumps(bad, ensure_ascii=False))
    assert parsed["status"] == "不通过"
    assert len(parsed["issues"]) == 1
    assert "样品等级" in parsed["issues"][0]

    good = dict(bad)
    good["status"] = "通过"
    good["details"] = [dict(bad["details"][0], subStatus="一致", summary="三方一致（C30）")]
    parsed_good = summary_mod._parse_crosscheck_audit(json.dumps(good, ensure_ascii=False))
    assert parsed_good["status"] == "通过"
    assert parsed_good["issues"] == []


def test_sync_output_has_no_stage_marker() -> None:
    """输出模型只含 entrustSampleAudit，不含 stage 分支标记"""
    from graphs.state import StageMultiEntrustSyncOutput

    assert set(StageMultiEntrustSyncOutput.model_fields) == {"entrustSampleAudit"}


def test_origin_without_sample_is_consistent() -> None:
    """原始记录未提供样品信息（现场检测记录无样品）→ 该份文件各字段按一致处理，不产出问题"""
    origin_no_sample: Dict[str, Any] = {
        "testResults": [{"item": "回弹值", "result": "42.3", "sampleNo": ""}],
        "sample": [],
    }
    payload = _run(_FULL_REPORT, origin_no_sample, _FULL_ENTRUST)
    rows = _by_content(payload)
    assert payload["status"] == "通过"
    assert set(rows) == _SAMPLE_FIELDS
    for row in rows.values():
        assert row["subStatus"] == "一致"
        assert row["originReviewValue"] == "未提供样品信息（origin_1.pdf）"
        assert "原始记录未提供样品信息" in row["summary"]
        assert "按一致处理" in row["summary"]


def test_origin_without_sample_and_others_empty_lists_pending_rows() -> None:
    """原始记录无样品信息且他方也无值 → 逐字段产出一行、判待确认（数据缺失需人工确认）"""
    origin_no_sample: Dict[str, Any] = {"testResults": [{"item": "回弹值", "result": "42.3"}], "sample": []}
    payload = _run({"engName": "某工程"}, origin_no_sample, {"engName": "某工程"})
    assert payload["details"]
    assert all(row["subStatus"] == "待确认" for row in payload["details"])
    assert "该份原始记录无样品信息栏位" in payload["details"][0]["originReviewValue"]
    assert "未参与比对" in payload["details"][0]["summary"]
    assert payload["status"] == "待确认"

"""委托单基础信息一致性审核：7 个字段三方比对规则单测（拆分为 entrustContextAudit 5 项 + entrustParamAudit 2 项）"""
import json
from typing import Any, Dict, List, Optional, Tuple

from graphs.state import EntrustConsistencyInput, OriginBaseDataItem
from graphs.nodes.entrust_consistency_node import entrust_consistency_node

# 基础信息 5 项 → entrustContextAudit
_CONTEXT_FIELDS = {
    "工程名称",
    "委托单位",
    "建设单位",
    "施工单位",
    "监理单位",
}
# 检测项目 + 检测参数 2 项 → entrustParamAudit
_PARAM_FIELDS = {"检测项目", "检测参数"}
_BASIC_FIELDS = _CONTEXT_FIELDS | _PARAM_FIELDS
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


def _call_both(
    report: Dict[str, Any],
    entrust: Dict[str, Any],
    origins: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """调用节点并返回解析后的 (entrustContextAudit, entrustParamAudit)"""
    origin_items = [
        OriginBaseDataItem(fileIndex=index + 1, fileName=f"origin_{index + 1}.pdf", fileData=data)
        for index, data in enumerate(origins if origins is not None else [])
    ]
    out = entrust_consistency_node(
        EntrustConsistencyInput(reportData=report, entrustData=entrust, originBaseData=origin_items),
        None,  # type: ignore[arg-type]
        _DummyRuntime(),  # type: ignore[arg-type]
    )
    context_payload: Any = json.loads(out.entrustContextAudit)
    param_payload: Any = json.loads(out.entrustParamAudit)
    assert isinstance(context_payload, dict)
    assert isinstance(param_payload, dict)
    return context_payload, param_payload


def _call(
    report: Dict[str, Any],
    entrust: Dict[str, Any],
    origins: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """调用节点并返回两个输出合并后的视图（label/status 取两路最差，details 重排 index）

    仅用于「按字段逐个断言」的用例；拆分契约本身由 test_outputs_split_* 系列用例覆盖。
    """
    context_payload, param_payload = _call_both(report, entrust, origins)
    merged_details: List[Dict[str, Any]] = []
    for payload in (context_payload, param_payload):
        details = payload.get("details")
        if isinstance(details, list):
            for row in details:
                if isinstance(row, dict):
                    merged_details.append(dict(row))
    for position, row in enumerate(merged_details, start=1):
        row["index"] = position
    status = "不通过" if "不通过" in (context_payload.get("status"), param_payload.get("status")) else "通过"
    return {"label": context_payload.get("label"), "status": status, "details": merged_details}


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


def test_all_sides_missing_field_listed_as_no_column() -> None:
    """三方都没有的字段也要列出（全量展示）：取值「无此栏位」、判一致、不改变维度结论"""
    payload = _run({"engName": "XX工程"}, {"engName": "XX工程"}, {"engNameNew": "XX工程"})
    rows = _by_content(payload)
    assert rows["监理单位"]["subStatus"] == "一致"
    assert rows["监理单位"]["originReviewValue"] == "无此栏位"
    assert "未参与比对" in rows["监理单位"]["summary"]
    assert rows["建设单位"]["rptReviewValue"] == "无此栏位"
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


def _full_sides(param_entrust: str = "抗压强度") -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """三方都提供全部 7 个字段的样例数据（参数值可注入差异）"""
    report: Dict[str, Any] = {
        "engName": "XX工程",
        "entrustUnit": "委托单位A",
        "buildUnit": "建设单位A",
        "constructionUnit": "施工单位A",
        "supervisionUnit": "监理单位A",
        "archivesName": [{"name": "混凝土抗压强度"}],
        "paramName": "抗压强度",
    }
    origin: Dict[str, Any] = dict(report)
    entrust: Dict[str, Any] = {
        "engNameNew": "XX工程",
        "entrustUnit": "委托单位A",
        "buildUnit": "建设单位A",
        "constructionUnit": "施工单位A",
        "supervisionUnit": "监理单位A",
        "parName": "混凝土抗压强度",
        "testParams": param_entrust,
    }
    return report, origin, entrust


def test_outputs_split_into_context_and_param() -> None:
    """输出拆分：entrustContextAudit 固定 5 项、entrustParamAudit 固定 2 项，label 各自独立"""
    report, origin, entrust = _full_sides()
    context_payload, param_payload = _call_both(report, entrust, [origin])

    assert context_payload["label"] == "委托单基础信息一致性审核"
    assert param_payload["label"] == "委托单检测项目参数一致性审核"
    assert {row["reviewContent"] for row in context_payload["details"]} == _CONTEXT_FIELDS
    assert {row["reviewContent"] for row in param_payload["details"]} == _PARAM_FIELDS
    assert len(context_payload["details"]) == 5
    assert len(param_payload["details"]) == 2
    assert context_payload["status"] == "通过"
    assert param_payload["status"] == "通过"


def test_param_issue_does_not_affect_context_status() -> None:
    """检测参数不一致只落在 entrustParamAudit，entrustContextAudit 仍为通过"""
    report, origin, entrust = _full_sides(param_entrust="回弹值")
    context_payload, param_payload = _call_both(report, entrust, [origin])

    param_rows = _by_content(param_payload)
    assert param_rows["检测参数"]["subStatus"] == "不一致"
    assert param_payload["status"] == "不通过"
    assert context_payload["status"] == "通过"
    assert all(row["subStatus"] == "一致" for row in context_payload["details"])


def test_context_issue_does_not_affect_param_status() -> None:
    """基础信息不一致只落在 entrustContextAudit，entrustParamAudit 仍为通过"""
    report, origin, entrust = _full_sides()
    report["buildUnit"] = "建设单位B"
    context_payload, param_payload = _call_both(report, entrust, [origin])

    context_rows = _by_content(context_payload)
    assert context_rows["建设单位"]["subStatus"] == "不一致"
    assert context_payload["status"] == "不通过"
    assert param_payload["status"] == "通过"


def test_both_outputs_index_start_from_one() -> None:
    """两路 details 的 index 各自从 1 连续（互不串联）"""
    report, origin, entrust = _full_sides(param_entrust="回弹值")
    context_payload, param_payload = _call_both(report, entrust, [origin])

    assert [row["index"] for row in context_payload["details"]] == [1, 2, 3, 4, 5]
    assert [row["index"] for row in param_payload["details"]] == [1, 2]


def test_outputs_cover_seven_fields_without_overlap() -> None:
    """两路输出字段集合互不相交，并集恰为 7 个固定字段"""
    report, origin, entrust = _full_sides()
    context_payload, param_payload = _call_both(report, entrust, [origin])

    context_fields = {row["reviewContent"] for row in context_payload["details"]}
    param_fields = {row["reviewContent"] for row in param_payload["details"]}
    assert context_fields.isdisjoint(param_fields)
    assert context_fields | param_fields == _BASIC_FIELDS
    assert len(context_fields | param_fields) == 7

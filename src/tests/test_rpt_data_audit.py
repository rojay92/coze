"""报告结果一致性审核（rptDataAudit）单元测试

覆盖确定性部分：结果行抽取、数值比对、两侧比对明细（只保留不通过项）、
多文件合并取值、无原始记录重算基线、状态/index 契约、证据复核以及汇总节点维度解析。
不发起任何大模型调用。
"""
import json
from typing import Any, Dict, List

from graphs.nodes._result_guard import guard_result_audit_json
from graphs.nodes.rpt_data_audit_node import (
    STATUS_FAIL,
    STATUS_PASS,
    _content_label,
    _details_with_origin,
    _details_without_origin,
    _payload,
    _recompute,
    _renumber,
    _rows_from_llm,
    _status_of,
)
from graphs.nodes.summary_audit_node import _parse_result_audit
from tools.result_rows_extract import (
    extract_result_rows,
    match_result,
    values_close,
)

REPORT_TEXT: str = """检测报告 第1页 共3页
样品编号：YP-001
抗压强度：35.6 MPa
坚固性：4%
检测依据：GB/T 50081-2019
判定依据：GB/T 50081-2019，抗压强度≥30MPa
"""

ORIGIN_TEXT: str = """原始记录 第1页 共1页
样品编号：YP-001
抗压强度：35.6 MPa
坚固性：3%
"""

FILE_A: str = "原始记录-1.pdf"
FILE_B: str = "原始记录-2.pdf"

DETAIL_KEYS: set = {
    "reviewContent",
    "rptReviewValue",
    "originReviewValue",
    "subStatus",
    "summary",
}


def _rows(text: str, source: str) -> List[Dict[str, Any]]:
    """抽取结果行（测试辅助）"""
    return extract_result_rows(text, source)


def _tagged(rows: List[Dict[str, Any]], file_name: str) -> List[Dict[str, Any]]:
    """给原始记录结果行打上来源文件名（测试辅助）"""
    tagged: List[Dict[str, Any]] = []
    for row in rows:
        merged: Dict[str, Any] = dict(row)
        merged["file_name"] = file_name
        tagged.append(merged)
    return tagged


def test_extract_result_rows_basic() -> None:
    rows: List[Dict[str, Any]] = _rows(REPORT_TEXT, "report")
    items: List[str] = [str(row["test_item"]) for row in rows]
    assert any("抗压强度" in item for item in items)
    assert any("坚固性" in item for item in items)
    # 页码行、标准编号行不应被当成结果行
    assert all("GB/T" not in str(row["value"]) for row in rows)
    # 样品编号应被继承到后续结果行
    assert all(str(row["sample"]) == "YP-001" for row in rows if row["sample"])


def test_values_close_and_match_result() -> None:
    assert values_close("35.6MPa", "35.60MPa") is True
    assert values_close("4%", "3%") is False
    assert match_result("35.6MPa", ["35.1MPa", "35.6MPa", "36.0MPa"]) is True
    # 报告给平均值、原始记录逐试件记录
    assert match_result("35.57MPa", ["35.1MPa", "35.6MPa", "36.0MPa"]) is True
    assert match_result("4%", ["3%"]) is False
    assert match_result("", ["3%"]) is None


def test_content_label() -> None:
    assert _content_label("YP-001", "坚固性") == "YP-001（坚固性）"
    assert _content_label("", "坚固性") == "坚固性"


def test_details_with_origin_only_failures() -> None:
    details: List[Dict[str, Any]] = _details_with_origin(
        _rows(REPORT_TEXT, "report"),
        _tagged(_rows(ORIGIN_TEXT, "origin1"), FILE_A),
    )
    # 抗压强度一致 → 不输出；坚固性 4% vs 3% → 不通过
    solid_items: List[Dict[str, Any]] = [
        item for item in details if "坚固性" in str(item["reviewContent"])
    ]
    assert len(solid_items) == 1
    solid: Dict[str, Any] = solid_items[0]
    assert set(solid.keys()) == DETAIL_KEYS
    assert solid["reviewContent"] == "YP-001（坚固性）"
    assert solid["subStatus"] == STATUS_FAIL
    assert solid["rptReviewValue"].startswith("4")
    assert "3%" in solid["originReviewValue"]
    assert FILE_A in solid["originReviewValue"]
    assert "不一致" in solid["summary"]
    assert not any("抗压强度" in str(item["reviewContent"]) for item in details)


def test_details_with_origin_missing_side() -> None:
    rpt_rows: List[Dict[str, Any]] = [
        {"sample": "YP-002", "test_item": "含泥量", "value": "1.2%"}
    ]
    org_rows: List[Dict[str, Any]] = [
        {"sample": "YP-002", "test_item": "泥块含量", "value": "0.3%", "file_name": FILE_A}
    ]
    details: List[Dict[str, Any]] = _details_with_origin(rpt_rows, org_rows)
    assert len(details) == 2
    missing_origin: List[Dict[str, Any]] = [
        item for item in details if item["originReviewValue"] == ""
    ]
    missing_report: List[Dict[str, Any]] = [
        item for item in details if item["rptReviewValue"] == ""
    ]
    assert len(missing_origin) == 1
    assert "原始记录中未找到" in missing_origin[0]["summary"]
    assert len(missing_report) == 1
    assert "报告中未找到" in missing_report[0]["summary"]
    assert FILE_A in missing_report[0]["originReviewValue"]


def test_details_with_origin_merges_same_item_across_files() -> None:
    org_rows: List[Dict[str, Any]] = _tagged(
        _rows(ORIGIN_TEXT, "origin1"), FILE_A
    ) + _tagged(_rows(ORIGIN_TEXT, "origin2"), FILE_B)
    passed: List[Dict[str, Any]] = _details_with_origin(
        [{"sample": "YP-001", "test_item": "坚固性", "value": "3%"}], org_rows
    )
    # 两侧一致 → 坚固性不输出（同名条目跨文件合并后任一命中即一致）
    assert [item for item in passed if "坚固性" in str(item["reviewContent"])] == []

    failed: List[Dict[str, Any]] = _details_with_origin(
        [{"sample": "YP-001", "test_item": "坚固性", "value": "4%"}], org_rows
    )
    solid_failed: List[Dict[str, Any]] = [
        item for item in failed if "坚固性" in str(item["reviewContent"])
    ]
    assert len(solid_failed) == 1
    origin_value: str = str(solid_failed[0]["originReviewValue"])
    assert FILE_A in origin_value and FILE_B in origin_value
    assert origin_value.count("3%") == 2


def test_details_with_origin_dedupes_duplicate_report_rows() -> None:
    rpt_rows: List[Dict[str, Any]] = [
        {"sample": "YP-001", "test_item": "坚固性", "value": "4%"},
        {"sample": "YP-001", "test_item": "坚固性", "value": "4%"},
    ]
    details: List[Dict[str, Any]] = _details_with_origin(
        rpt_rows, _tagged(_rows(ORIGIN_TEXT, "origin1"), FILE_A)
    )
    solid_items: List[Dict[str, Any]] = [
        item for item in details if "坚固性" in str(item["reviewContent"])
    ]
    assert len(solid_items) == 1


def test_rows_from_llm_requires_raw_evidence() -> None:
    text: str = "样品编号：YP-009\n抗压强度：35.6 MPa\n坚固性：4%"
    payload: Dict[str, Any] = {
        "rows": [
            {"sample": "YP-009", "testItem": "抗压强度", "value": "35.6MPa", "raw": "抗压强度：35.6 MPa"},
            {"sample": "YP-009", "testItem": "坚固性", "value": "9%", "raw": "坚固性：9%"},
        ]
    }
    rows: List[Dict[str, Any]] = _rows_from_llm(payload, "report", text)
    # 第二条 raw 原文中不存在 → 视为模型编造，整行丢弃
    assert len(rows) == 1
    assert rows[0]["test_item"] == "抗压强度"
    assert rows[0]["numeric"] == 35.6
    assert rows[0]["values"] == [35.6]

    empty: List[Dict[str, Any]] = _rows_from_llm({"rows": []}, "report", text)
    assert empty == []


def test_details_without_origin_recompute() -> None:
    payload: Dict[str, Any] = {
        "rows": [
            {
                "sample": "YP-003",
                "testItem": "抗压强度",
                "value": "35.57MPa",
                "raw": "抗压强度 35.1 35.6 36.0 平均值 35.57MPa",
            },
            {
                "sample": "YP-003",
                "testItem": "坚固性",
                "value": "4%",
                "raw": "坚固性：4%",
            },
        ]
    }
    text: str = "抗压强度 35.1 35.6 36.0 平均值 35.57MPa\n坚固性：4%"
    rpt_rows: List[Dict[str, Any]] = _rows_from_llm(payload, "report", text)
    details: List[Dict[str, Any]] = _details_without_origin(rpt_rows)
    # 重算一致 + 无可重算分项值 → 均按符合处理，不输出
    assert details == []


def test_details_without_origin_mismatch() -> None:
    text: str = "抗压强度 35.1 35.6 36.0 平均值 40MPa"
    payload: Dict[str, Any] = {
        "rows": [
            {"sample": "YP-003", "testItem": "抗压强度", "value": "40MPa", "raw": text}
        ]
    }
    rpt_rows: List[Dict[str, Any]] = _rows_from_llm(payload, "report", text)
    details: List[Dict[str, Any]] = _details_without_origin(rpt_rows)
    assert len(details) == 1
    item: Dict[str, Any] = details[0]
    assert set(item.keys()) == DETAIL_KEYS
    # 无原始记录时原始记录侧留空，重算值写入 summary
    assert item["originReviewValue"] == ""
    assert item["subStatus"] == STATUS_FAIL
    assert "重算" in item["summary"]


def test_recompute_average() -> None:
    row: Dict[str, Any] = {
        "value": "35.57MPa",
        "numeric": 35.57,
        "values": [35.1, 35.6, 36.0, 35.57],
        "unit": "MPa",
    }
    computed, unit = _recompute(row)
    assert computed is not None
    assert abs(computed - (35.1 + 35.6 + 36.0) / 3) < 1e-6
    assert unit == "MPa"
    # 分项不足 2 个 → 不可重算
    assert _recompute({"value": "4%", "numeric": 4.0, "values": [4.0], "unit": "%"}) == (None, "")


def test_status_of_and_renumber() -> None:
    assert _status_of([]) == STATUS_PASS
    assert _status_of([{"subStatus": STATUS_PASS}]) == STATUS_PASS
    assert _status_of([{"subStatus": STATUS_FAIL}]) == STATUS_FAIL
    numbered: List[Dict[str, Any]] = _renumber(
        [
            {"reviewContent": "A（x）", "subStatus": STATUS_FAIL},
            {"reviewContent": "B（y）", "subStatus": STATUS_FAIL},
        ]
    )
    assert [item["index"] for item in numbered] == [1, 2]


def test_payload_contract() -> None:
    raw: str = _payload(
        [
            {
                "reviewContent": "YP-001（坚固性）",
                "rptReviewValue": "4%",
                "originReviewValue": "3%（原始记录-1.pdf）",
                "subStatus": STATUS_FAIL,
                "summary": "报告结果 4% 与原始记录结果 3% 不一致",
            }
        ]
    )
    payload: Dict[str, Any] = json.loads(raw)
    # 契约：label + status + details，无顶层 summary、无 fileItem
    assert set(payload.keys()) == {"label", "status", "details"}
    assert payload["label"] == "报告结果一致性审核"
    assert payload["status"] == STATUS_FAIL
    assert payload["details"][0]["index"] == 1
    assert set(payload["details"][0].keys()) == DETAIL_KEYS | {"index"}

    empty: Dict[str, Any] = json.loads(_payload([]))
    assert empty["status"] == STATUS_PASS
    assert empty["details"] == []


def _fail_item(index: int, content: str, rpt_value: str, origin_value: str) -> Dict[str, Any]:
    """构造一条不通过明细（测试辅助）"""
    return {
        "index": index,
        "reviewContent": content,
        "rptReviewValue": rpt_value,
        "originReviewValue": origin_value,
        "subStatus": STATUS_FAIL,
        "summary": "结果不一致",
    }


def _result_payload(items: List[Dict[str, Any]], status: str = "不通过") -> str:
    """构造报告结果一致性审核输出（测试辅助）"""
    return json.dumps(
        {"label": "报告结果一致性审核", "status": status, "details": items},
        ensure_ascii=False,
    )


def test_guard_rejects_item_without_evidence() -> None:
    raw: str = _result_payload(
        [_fail_item(1, "YP-001（坚固性）", "88%", "99%（原始记录-1.pdf）")]
    )
    patched, actions, stats = guard_result_audit_json(raw, REPORT_TEXT, [ORIGIN_TEXT])
    result: Dict[str, Any] = json.loads(patched)
    assert stats["rejected"] == 1
    assert actions and actions[0]["rule"] == "R-EVIDENCE-MISSING"
    assert result["status"] == "通过"
    assert result["details"] == []


def test_guard_keeps_evidenced_mismatch() -> None:
    raw: str = _result_payload(
        [_fail_item(1, "YP-001（坚固性）", "4%", "3%（原始记录-1.pdf）")]
    )
    patched, actions, _stats = guard_result_audit_json(raw, REPORT_TEXT, [ORIGIN_TEXT])
    result: Dict[str, Any] = json.loads(patched)
    # 两侧数值都在原文中出现 → 证据充分，保留不通过
    assert result["status"] == "不通过"
    assert len(result["details"]) == 1
    assert result["details"][0]["subStatus"] == STATUS_FAIL
    assert not actions


def test_guard_removes_numeric_equal_mismatch() -> None:
    raw: str = _result_payload(
        [_fail_item(1, "YP-001（抗压强度）", "35.6MPa", "35.6MPa（原始记录-1.pdf）")]
    )
    patched, actions, _stats = guard_result_audit_json(raw, REPORT_TEXT, [ORIGIN_TEXT])
    result: Dict[str, Any] = json.loads(patched)
    # 数值实际一致 → 不通过项不成立，移除并重算 status
    assert result["status"] == "通过"
    assert result["details"] == []
    assert actions and actions[0]["rule"] == "R-NUM-EQUAL"


def test_guard_renumbers_after_removal() -> None:
    raw: str = _result_payload(
        [
            _fail_item(1, "YP-001（抗压强度）", "35.6MPa", "35.6MPa（原始记录-1.pdf）"),
            _fail_item(2, "YP-001（坚固性）", "4%", "3%（原始记录-1.pdf）"),
        ]
    )
    patched, _actions, _stats = guard_result_audit_json(raw, REPORT_TEXT, [ORIGIN_TEXT])
    result: Dict[str, Any] = json.loads(patched)
    assert len(result["details"]) == 1
    assert result["details"][0]["index"] == 1
    assert "坚固性" in str(result["details"][0]["reviewContent"])


def test_summary_parse_result_audit() -> None:
    raw: str = _result_payload(
        [_fail_item(1, "YP-001（坚固性）", "4%", "3%（原始记录-1.pdf）")]
    )
    parsed: Dict[str, Any] = _parse_result_audit(raw)
    assert parsed["status"] == "不通过"
    assert parsed["passed"] is False
    # 问题条目：样品（参数）：报告 X / 原始记录 Y（文件名），不再重复 summary 全文
    assert parsed["issues"] == ["YP-001（坚固性）：报告 4% / 原始记录 3%（原始记录-1.pdf）"]
    assert parsed["place_count"] == 1
    assert len(parsed["items"]) == 1
    assert parsed["overall_summary"] == "检测结果一致性审核不通过：共 1 项不一致（涉及 1 个样品）"


def test_summary_parse_result_audit_passed() -> None:
    parsed: Dict[str, Any] = _parse_result_audit(_result_payload([], status="通过"))
    assert parsed["passed"] is True
    assert parsed["issues"] == []
    assert parsed["place_count"] == 0
    assert parsed["overall_summary"] == "检测结果与原始记录一致"
    assert _parse_result_audit("") == {}
    assert _parse_result_audit("[1,2,3]") == {}


def test_summary_result_issue_text_missing_sides() -> None:
    raw: str = _result_payload(
        [
            {
                "index": 1,
                "reviewContent": "YP-001（坚固性）",
                "rptReviewValue": "4%",
                "originReviewValue": "",
                "subStatus": STATUS_FAIL,
                "summary": "原始记录中未找到YP-001（坚固性）的检测结果",
            },
            {
                "index": 2,
                "reviewContent": "YP-002（含泥量）",
                "rptReviewValue": "",
                "originReviewValue": "1.2%（原始记录-1.pdf）",
                "subStatus": STATUS_FAIL,
                "summary": "报告中未找到YP-002（含泥量）的检测结果",
            },
            {
                "index": 3,
                "reviewContent": "YP-003（抗压强度）",
                "rptReviewValue": "40MPa",
                "originReviewValue": "",
                "subStatus": STATUS_FAIL,
                "summary": "无原始记录：按报告内分项值重算为 35.57MPa，与报告结果 40MPa 不一致",
            },
        ]
    )
    parsed: Dict[str, Any] = _parse_result_audit(raw)
    assert parsed["issues"][0] == "YP-001（坚固性）：报告 4% / 原始记录 缺失"
    assert parsed["issues"][1] == "YP-002（含泥量）：报告 缺失 / 原始记录 1.2%（原始记录-1.pdf）"
    assert parsed["issues"][2] == "YP-003（抗压强度）：报告 40MPa / 重算 35.57MPa（无原始记录）"
    assert parsed["place_count"] == 3
    assert "涉及 3 个样品" in parsed["overall_summary"]


def test_summary_result_issue_order_and_dedupe() -> None:
    raw: str = _result_payload(
        [
            {
                "index": 2,
                "reviewContent": "YP-002（坚固性）",
                "rptReviewValue": "4%",
                "originReviewValue": "3%（原始记录-1.pdf）",
                "subStatus": STATUS_FAIL,
                "summary": "结果不一致",
            },
            {
                "index": 1,
                "reviewContent": "YP-001（抗压强度）",
                "rptReviewValue": "35.6MPa",
                "originReviewValue": "35.5MPa（原始记录-1.pdf）",
                "subStatus": STATUS_FAIL,
                "summary": "结果不一致",
            },
            {
                "index": 3,
                "reviewContent": "YP-001（抗压强度）",
                "rptReviewValue": "35.6MPa",
                "originReviewValue": "35.7MPa（原始记录-2.pdf）",
                "subStatus": STATUS_FAIL,
                "summary": "结果不一致",
            },
        ]
    )
    parsed: Dict[str, Any] = _parse_result_audit(raw)
    # 按 index 升序，同一审核内容只计一次
    assert len(parsed["issues"]) == 2
    assert parsed["issues"][0].startswith("YP-001（抗压强度）")
    assert parsed["place_count"] == 2


def test_summary_result_fail_without_details() -> None:
    parsed: Dict[str, Any] = _parse_result_audit(_result_payload([], status="不通过"))
    assert parsed["issues"] == ["检测结果一致性审核未通过（明细缺失）"]
    assert parsed["place_count"] == 1
    assert parsed["status"] == "不通过"
    assert parsed["passed"] is False

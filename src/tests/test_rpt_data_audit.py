"""报告结果一致性审核（rptDataAudit）单元测试

覆盖确定性部分：结果行抽取、数值比对、两侧比对明细、无原始记录重算基线、
状态/总述归一、证据复核（假阳性剔除与数值纠正）以及汇总节点维度解析。
不发起任何大模型调用。
"""
import json
from typing import Any, Dict, List

from graphs.nodes._result_guard import guard_result_audit_json
from graphs.nodes.rpt_data_audit_node import (
    STATUS_FAIL,
    STATUS_PASS,
    _details_with_origin,
    _details_without_origin,
    _payload,
    _recompute,
    _rows_from_llm,
    _status_of,
    _summary_of,
)
from graphs.nodes.summary_audit_node import _parse_result_audit
from tools.result_rows_extract import (
    extract_recompute_candidates,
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


def _rows(text: str, source: str) -> List[Dict[str, Any]]:
    """抽取结果行（测试辅助）"""
    return extract_result_rows(text, source)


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


def test_details_with_origin_mismatch_and_missing() -> None:
    details: List[Dict[str, Any]] = _details_with_origin(
        _rows(REPORT_TEXT, "report"),
        _rows(ORIGIN_TEXT, "origin1"),
    )
    by_item: Dict[str, Dict[str, Any]] = {str(item["testItem"]): item for item in details}
    strong: Dict[str, Any] = next(value for key, value in by_item.items() if "抗压强度" in key)
    solid: Dict[str, Any] = next(value for key, value in by_item.items() if "坚固性" in key)
    assert strong["match"] is True
    assert "一致" in str(strong["note"])
    assert solid["match"] is False
    assert "不一致" in str(solid["note"])
    assert set(["sample", "testItem", "orgResult", "rptResult", "match", "note"]) <= set(solid.keys())


def test_details_with_origin_missing_side() -> None:
    # 报告侧独有项：原始记录缺失 → match=false + note 含「缺失」
    rpt_rows: List[Dict[str, Any]] = [
        {"sample": "YP-002", "test_item": "含泥量", "value": "1.2%"}
    ]
    org_rows: List[Dict[str, Any]] = [
        {"sample": "YP-002", "test_item": "泥块含量", "value": "0.3%"}
    ]
    details: List[Dict[str, Any]] = _details_with_origin(rpt_rows, org_rows)
    assert len(details) == 2
    for item in details:
        assert item["match"] is False
        assert "缺失" in str(item["note"])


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
    by_item: Dict[str, Dict[str, Any]] = {str(item["testItem"]): item for item in details}
    # 分项值 ≥2 → 重算平均值并与报告结果比对，一致
    assert by_item["抗压强度"]["match"] is True
    assert "重算" in str(by_item["抗压强度"]["rptResult"])
    # 无可重算分项值 → 按符合处理
    assert by_item["坚固性"]["match"] is True
    assert "未列出可重算的分项值" in str(by_item["坚固性"]["note"])
    for item in details:
        assert "orgResult" not in item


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


def test_status_and_summary() -> None:
    passed: List[Dict[str, Any]] = [{"sample": "A", "testItem": "x", "match": True}]
    failed: List[Dict[str, Any]] = [
        {"sample": "A", "testItem": "x", "match": True},
        {"sample": "B", "testItem": "y", "match": False},
    ]
    assert _status_of(passed) == STATUS_PASS
    assert _status_of(failed) == STATUS_FAIL
    assert _summary_of(passed, True) == "所有样品检测结果与原始记录一致"
    assert "1 项检测结果不一致" in _summary_of(failed, True)
    assert "涉及样品 B" in _summary_of(failed, True)
    assert _summary_of([], False, fallback="未抽取到结果行") == "未抽取到结果行"


def test_payload_contract() -> None:
    raw: str = _payload(STATUS_PASS, "所有样品检测结果与原始记录一致", [])
    payload: Dict[str, Any] = json.loads(raw)
    assert payload["label"] == "报告结果一致性审核"
    assert payload["status"] == STATUS_PASS
    assert payload["details"] == []


def test_guard_rejects_item_without_evidence() -> None:
    payload: Dict[str, Any] = {
        "label": "报告结果一致性审核",
        "status": "不通过",
        "summary": "共 1 项检测结果不一致",
        "details": [
            {
                "sample": "YP-001",
                "testItem": "坚固性",
                "orgResult": "99%",
                "rptResult": "88%",
                "match": False,
                "note": "检测参数坚固性结果不一致",
            }
        ],
    }
    patched, actions, stats = guard_result_audit_json(
        json.dumps(payload, ensure_ascii=False), REPORT_TEXT, [ORIGIN_TEXT]
    )
    result: Dict[str, Any] = json.loads(patched)
    assert stats["rejected"] == 1
    assert actions and actions[0]["rule"] == "R-EVIDENCE-MISSING"
    assert result["status"] == "通过"
    assert result["details"] == []


def test_guard_keeps_evidenced_mismatch() -> None:
    payload: Dict[str, Any] = {
        "label": "报告结果一致性审核",
        "status": "不通过",
        "summary": "共 1 项检测结果不一致",
        "details": [
            {
                "sample": "YP-001",
                "testItem": "坚固性",
                "orgResult": "3%",
                "rptResult": "4%",
                "match": False,
                "note": "检测参数坚固性结果不一致",
            }
        ],
    }
    patched, actions, stats = guard_result_audit_json(
        json.dumps(payload, ensure_ascii=False), REPORT_TEXT, [ORIGIN_TEXT]
    )
    result: Dict[str, Any] = json.loads(patched)
    # 两侧数值都在原文中出现 → 证据充分，保留不一致
    assert result["status"] == "不通过"
    assert len(result["details"]) == 1
    assert not actions


def test_guard_fixes_numeric_equal_mismatch() -> None:
    payload: Dict[str, Any] = {
        "label": "报告结果一致性审核",
        "status": "不通过",
        "summary": "共 1 项检测结果不一致",
        "details": [
            {
                "sample": "YP-001",
                "testItem": "抗压强度",
                "orgResult": "35.6MPa",
                "rptResult": "35.6MPa",
                "match": False,
                "note": "误判不一致",
            }
        ],
    }
    patched, actions, _stats = guard_result_audit_json(
        json.dumps(payload, ensure_ascii=False), REPORT_TEXT, [ORIGIN_TEXT]
    )
    result: Dict[str, Any] = json.loads(patched)
    assert result["details"][0]["match"] is True
    assert result["status"] == "通过"
    assert actions and actions[0]["rule"] == "R-NUM-EQUAL"


def test_summary_parse_result_audit() -> None:
    raw: str = _payload(
        STATUS_FAIL,
        "共 1 项检测结果不一致",
        [
            {
                "sample": "YP-001",
                "testItem": "坚固性",
                "orgResult": "4%",
                "rptResult": "3%",
                "match": False,
                "note": "检测参数坚固性结果不一致",
            },
            {
                "sample": "YP-001",
                "testItem": "抗压强度",
                "orgResult": "35.6MPa",
                "rptResult": "35.6MPa",
                "match": True,
                "note": "检测参数抗压强度结果一致",
            },
        ],
    )
    parsed: Dict[str, Any] = _parse_result_audit(raw)
    assert parsed["status"] == "不通过"
    assert parsed["passed"] is False
    assert len(parsed["issues"]) == 1
    assert "坚固性" in parsed["issues"][0]
    assert "YP-001" in parsed["issues"][0]


def test_summary_parse_result_audit_empty() -> None:
    assert _parse_result_audit("") == {}
    assert _parse_result_audit("[1,2,3]") == {}

"""报告侧判定依据 judgStandards 抽取接入的单元测试

覆盖：
1. 候选表标签隔离（判定依据 → judgStandards，检测依据 → detectionStandards）
2. 报告结构化抽取的两类标准对象化归一（与原始记录侧 judgStandards 结构一致）
3. 检测依据/判定依据审核取数入口对对象数组的兼容
4. 判定依据比对（一致 / 不一致 / 版本差异）
"""

from __future__ import annotations

from typing import Any, Dict, List

from graphs.nodes._field_assembler import build_candidates
from graphs.nodes._field_assembler import _match_field
from graphs.nodes.rpt_standard_audit_node import _report_standards, _std_list
from graphs.nodes.structured_extract_node import (
    _normalize_judg_standards,
    _normalize_standards,
    _to_std_objects,
)
from tools.std_basis import basis_equal, detection_basis, judg_basis

_REPORT_TEXT: str = (
    "检测依据：GB/T 50081-2019《混凝土物理力学性能试验方法标准》\n"
    "判定依据：GB/T 50107-2010《混凝土强度检验评定标准》\n"
    "备注：无\n"
)


# ---------------------------------------------------------------- 候选表标签隔离


def test_match_field_separates_judg_and_detection() -> None:
    assert _match_field("判定依据") == "judgStandards"
    assert _match_field("判定依据标准") == "judgStandards"
    assert _match_field("评定依据") == "judgStandards"
    assert _match_field("检测依据") == "detectionStandards"
    assert _match_field("试验依据") == "detectionStandards"


def test_build_candidates_keeps_two_basis_apart() -> None:
    result: Dict[str, Any] = build_candidates(_REPORT_TEXT)
    detection_codes: List[str] = [item["code"] for item in result["arrays"]["detectionStandards"]]
    judg_codes: List[str] = [item["code"] for item in result["arrays"]["judgStandards"]]

    assert "GB/T50081-2019" in detection_codes
    assert "GB/T50107-2010" not in detection_codes
    assert "GB/T50107-2010" in judg_codes
    assert "GB/T50081-2019" not in judg_codes


def test_build_candidates_without_judg_label_has_empty_judg_array() -> None:
    result: Dict[str, Any] = build_candidates("检测依据：GB/T 50081-2019\n")
    assert result["arrays"]["judgStandards"] == []
    assert [item["code"] for item in result["arrays"]["detectionStandards"]] == ["GB/T50081-2019"]


# ---------------------------------------------------------------- 结构化归一


def test_to_std_objects_normalizes_dict_and_string() -> None:
    items: List[dict] = _to_std_objects(
        [
            {"code": "gb/t 50107—2010", "name": "混凝土强度检验评定标准", "type": "国家标准"},
            "GB/T 50107-2010《混凝土强度检验评定标准》",
        ]
    )
    assert items == [
        {
            "code": "GB/T 50107-2010",
            "name": "混凝土强度检验评定标准",
            "type": "国家标准",
            "year": "2010",
        }
    ]


def test_to_std_objects_supports_chinese_keys_and_type_fallback() -> None:
    items: List[dict] = _to_std_objects([{"编号": "JGJ/T 23-2011", "名称": "回弹法检测混凝土抗压强度技术规程"}])
    assert items[0]["code"] == "JGJ/T 23-2011"
    assert items[0]["name"] == "回弹法检测混凝土抗压强度技术规程"
    assert items[0]["type"] == "行业标准"
    assert items[0]["year"] == "2011"


def test_to_std_objects_handles_empty_input() -> None:
    assert _to_std_objects(None) == []
    assert _to_std_objects([]) == []
    assert _to_std_objects("") == []


def test_both_basis_share_the_same_structure() -> None:
    payload: Dict[str, Any] = {
        "detectionStandards": [{"code": "GB/T 50081-2019", "name": "混凝土物理力学性能试验方法标准"}],
        "judgStandards": [{"code": "GB/T 50107-2010", "name": "混凝土强度检验评定标准"}],
    }
    detection: List[dict] = _normalize_standards(payload)
    judg: List[dict] = _normalize_judg_standards(payload)
    assert set(detection[0].keys()) == set(judg[0].keys()) == {"code", "name", "type", "year"}
    assert detection[0]["code"] == "GB/T 50081-2019"
    assert judg[0]["code"] == "GB/T 50107-2010"


# ---------------------------------------------------------------- 审核取数兼容


def test_report_standards_accepts_object_array() -> None:
    report_data: Dict[str, Any] = {
        "detectionStandards": [
            {"code": "GB/T 50081-2019", "name": "混凝土物理力学性能试验方法标准", "type": "国家标准", "year": "2019"}
        ]
    }
    assert _report_standards(report_data, "") == ["GB/T 50081-2019"]


def test_std_list_accepts_object_array() -> None:
    assert _std_list([{"code": "GB 50204-2015"}]) == ["GB 50204-2015"]
    assert _std_list([{"编号": "GB 50204-2015"}]) == ["GB 50204-2015"]
    assert _std_list(["GB 50204-2015"]) == ["GB 50204-2015"]


def test_detection_basis_renders_object_array() -> None:
    report_data: Dict[str, Any] = {
        "detectionStandards": [{"code": "GB/T 50081-2019", "name": "混凝土物理力学性能试验方法标准"}]
    }
    assert detection_basis(report_data, "") == "混凝土物理力学性能试验方法标准(GB/T 50081-2019)"


# ---------------------------------------------------------------- 判定依据取数与比对


def test_judg_basis_prefers_structured_report_data() -> None:
    report_data: Dict[str, Any] = {
        "judgStandards": [
            {"code": "GB/T 50107-2010", "name": "混凝土强度检验评定标准", "type": "国家标准", "year": "2010"}
        ]
    }
    # 结构化存在时不再走正文正则（正文给的是另一个标准）
    assert judg_basis(report_data, "判定依据：GB 50204-2015《混凝土结构工程施工质量验收规范》") == (
        "混凝土强度检验评定标准(GB/T 50107-2010)"
    )


def test_judg_basis_falls_back_to_text() -> None:
    assert judg_basis({}, _REPORT_TEXT) == "GB/T 50107-2010"
    assert judg_basis({}, "无任何依据") == ""


def test_basis_equal_same_and_version_diff() -> None:
    same, note = basis_equal("混凝土强度检验评定标准(GB/T 50107-2010)", "GB/T 50107-2010")
    assert same is True
    assert note == "原始记录与报告判定依据一致"

    differ, note2 = basis_equal("GB/T 50107-2002", "GB/T 50107-2010")
    assert differ is False
    assert "版本" in note2 or "不一致" in note2

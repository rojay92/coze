"""回归测试：候选编号唯一性 + 回填字段类型安全

背景：报告「检测依据」被写成委托单号 WFJA001GCS265604。
根因是候选编号撞号（entrustNo=E9 与 detectionStandards=E9），
apply_evidence 只索引 fields，把数组字段按标量覆盖。
"""
from __future__ import annotations

import sys
from typing import Any, Dict, List

import pytest

sys.path.insert(0, "src")

from graphs.nodes._field_assembler import (  # noqa: E402
    STRUCTURED_ARRAY_FIELDS,
    _assign_ids,
    apply_evidence,
    augment_missing,
    build_candidates,
    fill_from_candidates,
)
from graphs.nodes.structured_extract_node import _to_std_objects  # noqa: E402

REPORT_TEXT = """【第1页】
检测单位名称：中大智能科技股份有限公司        报告编号：BFJA001SC13260160
委托单位：湖南自由贸易试验区临空产业投资集团有限公司
工程名称：机场中轴城际快速干道南段（江杉高速-香樟路城际快速干道）
委托单号：WFJA001GCS265604
样品编号：YFJA001SCS265604-01
检测依据：JGJ/T 70-2009             判定依据：/
检测：      审核：      批准：      （盖章）日期：2026年06月24日
"""


def _all_ids(result: Dict[str, Any]) -> List[str]:
    ids: List[str] = []
    for bucket in list((result.get("fields") or {}).values()) + list((result.get("arrays") or {}).values()):
        for item in bucket or []:
            if isinstance(item, dict) and item.get("id"):
                ids.append(str(item["id"]))
    return ids


def test_assign_ids_is_idempotent_and_unique() -> None:
    """二次排号（augment_missing 场景）后编号仍全局唯一"""
    result: Dict[str, Any] = build_candidates(REPORT_TEXT)
    first_ids: List[str] = _all_ids(result)
    assert first_ids, "示例文本应装配出候选"

    # 模拟补抽：第二轮新增一个字段候选（本次线上事故的导火索）
    fields: Dict[str, List[Dict[str, Any]]] = result.setdefault("fields", {})
    fields.setdefault("archivesName", []).append(
        {"value": "审核： 批准：（盖章）日期", "page": 0, "source": "fuzzy_kv", "label": "检测"}
    )
    _assign_ids(result)

    ids: List[str] = _all_ids(result)
    assert len(ids) == len(set(ids)), f"候选编号出现重复：{ids}"

    array_ids: List[str] = [
        str(item["id"]) for item in (result.get("arrays") or {}).get("detectionStandards") or [] if item.get("id")
    ]
    field_ids: List[str] = [
        str(item["id"]) for item in (result.get("fields") or {}).get("entrustNo") or [] if item.get("id")
    ]
    assert not (set(array_ids) & set(field_ids)), "数组候选与字段候选不得共用编号"


def test_augment_missing_keeps_ids_unique() -> None:
    """真实流程（build → augment）后编号唯一"""
    result: Dict[str, Any] = build_candidates(REPORT_TEXT)
    result = augment_missing(REPORT_TEXT, result)
    ids: List[str] = _all_ids(result)
    assert len(ids) == len(set(ids)), f"候选编号出现重复：{ids}"


def test_apply_evidence_rejects_cross_field_array_reference() -> None:
    """历史撞号数据（同为 E9）下，不允许把委托单号写进 detectionStandards"""
    candidates: Dict[str, Any] = {
        "fields": {
            "entrustNo": [{"value": "WFJA001GCS265604", "page": 1, "source": "kv", "label": "委托单号", "id": "E9"}],
        },
        "arrays": {"detectionStandards": [{"code": "JGJ/T70-2009", "page": 1, "id": "E9"}]},
    }
    data: Dict[str, Any] = {"detectionStandards": [{"code": "JGJ/T 70-2009", "name": "", "type": "行业标准", "year": "2009"}]}
    issues: List[Dict[str, Any]] = []

    corrected, conflicts = apply_evidence(data, candidates, {"detectionStandards": "E9"}, issues)

    assert corrected["detectionStandards"] == data["detectionStandards"], "数组字段不允许被标量覆盖"
    assert conflicts == []
    assert any(issue.get("reason") == "field_mismatch" for issue in issues), issues


def test_apply_evidence_ignores_array_candidate() -> None:
    """编号属于数组候选（归属正确）时也不做标量回填"""
    candidates: Dict[str, Any] = {
        "fields": {"entrustNo": [{"value": "WFJA001GCS265604", "page": 1, "source": "kv", "id": "E1"}]},
        "arrays": {"detectionStandards": [{"code": "JGJ/T70-2009", "page": 1, "id": "E2"}]},
    }
    data: Dict[str, Any] = {"detectionStandards": [{"code": "JGJ/T 70-2009", "name": "", "type": "行业标准", "year": "2009"}]}
    issues: List[Dict[str, Any]] = []

    corrected, _ = apply_evidence(data, candidates, {"detectionStandards": "E2"}, issues)

    assert isinstance(corrected["detectionStandards"], list)
    assert any(issue.get("reason") == "array_field_scalar" for issue in issues), issues


def test_apply_evidence_applies_scalar_field_reference() -> None:
    """正常标量字段回填不受影响"""
    candidates: Dict[str, Any] = {
        "fields": {
            "entrustUnit": [{"value": "湖南自由贸易试验区临空产业投资集团有限公司", "page": 1, "source": "kv", "id": "E1"}]
        },
        "arrays": {},
    }
    corrected, conflicts = apply_evidence({"entrustUnit": ""}, candidates, {"entrustUnit": "E1"})

    assert corrected["entrustUnit"] == "湖南自由贸易试验区临空产业投资集团有限公司"
    assert conflicts == []


def test_apply_evidence_unknown_reference_keeps_value() -> None:
    """编号不存在时保持原值并留痕"""
    candidates: Dict[str, Any] = {"fields": {"entrustUnit": [{"value": "A单位", "source": "kv", "id": "E1"}]}, "arrays": {}}
    issues: List[Dict[str, Any]] = []
    corrected, _ = apply_evidence({"entrustUnit": "A单位"}, candidates, {"entrustUnit": "E99"}, issues)
    assert corrected["entrustUnit"] == "A单位"
    assert any(issue.get("reason") == "unknown_reference" for issue in issues), issues


@pytest.mark.parametrize("bad_value", ["WFJA001GCS265604", "YFJA001SCS265604-01", 12345, ["WFJA001GCS265604"]])
def test_to_std_objects_rejects_non_standard_value(bad_value: Any) -> None:
    """非标准值（委托单号等）不得被静默当成标准名称"""
    assert _to_std_objects(bad_value) == []


@pytest.mark.parametrize(
    "good_value",
    [
        "JGJ/T 70-2009",
        "JGJ/T 70-2009《建筑砂浆基本性能试验方法标准》",
        [{"code": "JGJ/T 70-2009", "name": "", "type": "行业标准", "year": "2009"}],
    ],
)
def test_to_std_objects_keeps_valid_standard(good_value: Any) -> None:
    """合法标准值仍能正常归一"""
    result: List[dict] = _to_std_objects(good_value)
    assert len(result) == 1
    assert result[0]["code"] == "JGJ/T 70-2009"


def test_fill_from_candidates_skips_array_fields() -> None:
    """候选回补不得把 list 字段写成 str"""
    candidates: Dict[str, Any] = {
        "fields": {"judgStandards": [{"value": "GB/T 50081-2019", "source": "kv", "id": "E1"}]},
        "arrays": {},
    }
    data: Dict[str, Any] = {"judgStandards": []}
    filled_data, filled = fill_from_candidates(data, candidates)

    assert filled_data["judgStandards"] == []
    assert "judgStandards" not in filled
    assert "judgStandards" in STRUCTURED_ARRAY_FIELDS

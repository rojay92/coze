"""原始记录标准一致性审核（检测依据）回归用例

口径（2026-05，与仪器一致性审核对齐）：
- 以每份原始记录文件为主侧，单文件内去重，不跨文件汇总/补全；
- 报告不存在该标准、同号名称不同、同号年代号不同、同名不同号 → 不一致；
- 报告侧多出的标准不判定、不计数、不出明细；
- 本份文件无检测依据 → 通过 + 说明；无效文件跳过。
"""
import json
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from graphs.nodes.rpt_standard_audit_node import (
    _basis_list,
    _dedupe_in_file,
    _std_payload,
    rpt_standard_audit_node,
)
from graphs.state import OriginBaseDataItem, OriginRecordText, RptStandardAuditInput

STD_A: Dict[str, str] = {
    "code": "GB/T 50081-2019",
    "name": "混凝土物理力学性能试验方法标准",
}
STD_B: Dict[str, str] = {
    "code": "JGJ/T 23-2011",
    "name": "回弹法检测混凝土抗压强度技术规程",
}


def _rpt(value: List[Any]) -> List[Dict[str, Any]]:
    return _dedupe_in_file(_basis_list(value))


def _run(report: List[Any], files: List[Any]) -> Dict[str, Any]:
    """files: [(fileData, valid), ...]"""
    origin_items: List[OriginBaseDataItem] = []
    origin_texts: List[OriginRecordText] = []
    for position, (file_data, valid) in enumerate(files, 1):
        origin_items.append(
            OriginBaseDataItem(
                fileIndex=position,
                fileName=f"f{position}.pdf",
                fileData=file_data,
                valid=valid,
            )
        )
        origin_texts.append(
            OriginRecordText(
                fileIndex=position, fileName=f"f{position}.pdf", fileText=""
            )
        )
    state = RptStandardAuditInput(
        reportData={"detectionStandards": report},
        originBaseData=origin_items,
        reportText="",
        originTexts=origin_texts,
    )
    out = rpt_standard_audit_node(state, None, None)  # type: ignore[arg-type]
    return json.loads(out.originStdAudit)


# ---------------------------------------------------------------- 单份文件
def test_partial_coverage_passes() -> None:
    """本份文件只引用报告中的一部分标准 → 通过；引用项逐条列出（一致，全量展示）"""
    payload = _std_payload(_rpt([STD_A, STD_B]), {"detectionStandards": [STD_A]})
    assert payload["itemStatus"] == "通过"
    assert [row["subStatus"] for row in payload["details"]] == ["一致"]
    assert "与报告一致" in payload["details"][0]["summary"]


def test_in_file_duplicates_are_deduped() -> None:
    """同一份文件内同一标准重复出现 → 只比一条"""
    payload = _std_payload(
        _rpt([STD_A]), {"detectionStandards": [STD_A, STD_A, STD_A]}
    )
    assert payload["itemStatus"] == "通过"
    assert len(payload["details"]) == 1


def test_version_diff_fails() -> None:
    old = {"code": "GB/T 50081-2002", "name": "普通混凝土力学性能试验方法标准"}
    payload = _std_payload(_rpt([STD_A]), {"detectionStandards": [old]})
    assert payload["itemStatus"] == "不通过"
    row = payload["details"][0]
    assert row["subStatus"] == "不一致"
    assert "版本不同" in row["summary"]


def test_same_code_diff_name_fails() -> None:
    renamed = {"code": "GB/T 50081-2019", "name": "混凝土力学性能试验方法"}
    payload = _std_payload(_rpt([STD_A]), {"detectionStandards": [renamed]})
    assert payload["itemStatus"] == "不通过"
    assert "名称不一致" in payload["details"][0]["summary"]


def test_missing_in_report_fails() -> None:
    payload = _std_payload(_rpt([STD_A]), {"detectionStandards": [STD_B]})
    assert payload["itemStatus"] == "不通过"
    assert "报告中未标注该检测依据" in payload["details"][0]["summary"]


def test_same_name_diff_code_fails() -> None:
    renamed_code = {"code": "JGJ 23-2011", "name": STD_B["name"]}
    payload = _std_payload(_rpt([STD_B]), {"detectionStandards": [renamed_code]})
    assert payload["itemStatus"] == "不通过"
    assert "标准号不一致" in payload["details"][0]["summary"]


def test_no_origin_std_passes_with_note() -> None:
    payload = _std_payload(_rpt([STD_A]), {})
    assert payload["itemStatus"] == "通过"
    assert "未标注检测依据" in payload["details"][0]["summary"]


def test_both_sides_empty_passes() -> None:
    payload = _std_payload([], {})
    assert payload["itemStatus"] == "通过"
    assert "均未解析出检测依据" in payload["details"][0]["summary"]


# ---------------------------------------------------------------- 整节点
def test_files_are_independent_not_cross_filled() -> None:
    """A 只引用 A、B 只引用 B，报告两条 → 两份各自通过（不跨文件补全）"""
    payload = _run([STD_A, STD_B], [({"detectionStandards": [STD_A]}, True), ({"detectionStandards": [STD_B]}, True)])
    assert payload["status"] == "通过"
    assert [item["itemStatus"] for item in payload["fileItem"]] == ["通过", "通过"]
    assert [item["fileIndex"] for item in payload["fileItem"]] == [1, 2]


def test_report_extra_standard_ignored() -> None:
    payload = _run([STD_A, STD_B], [({"detectionStandards": [STD_A]}, True)])
    assert payload["status"] == "通过"
    rows = payload["fileItem"][0]["details"]
    assert all("JGJ/T 23-2011" not in row["rptReviewValue"] for row in rows)


def test_invalid_file_skipped() -> None:
    payload = _run(
        [STD_A],
        [({"detectionStandards": [STD_A]}, False), ({"detectionStandards": [STD_A]}, True)],
    )
    assert payload["status"] == "通过"
    assert [item["fileIndex"] for item in payload["fileItem"]] == [2]


def test_no_origin_files_passes() -> None:
    payload = _run([STD_A], [])
    assert payload["status"] == "通过"
    assert payload["fileItem"] == []

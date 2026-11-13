"""原始记录日期逻辑审核节点（origin_date_logic_audit）行为约束

覆盖：
1) 逐份审核每份原始记录**自身**的日期链，只读取该份 fileData 的
   testDate（试验日期，单点）/ detectionDate（检测日期，单点）/
   detectionStartDate、detectionEndDate（检测日期为时间段时的开始、结束日期）/
   formDate（成型日期）/ ageDate（龄期）/ recordDate（记录日期）；
2) 不引用报告日期、不引用委托单日期、不跨文件合并（各份结论相互独立）；
3) 输出契约：label + status + fileItem[{fileIndex,fileName,itemStatus,details[index,reviewContent,reviewValue,subStatus,summary]}]，
   details 全量含通过项，reviewValue/summary 不标注日期来源；
4) 规则两端日期都能解析才审核，缺失/无法解析的规则直接跳过（不判不通过）；
   一份内无可判定规则 details 为空、判「通过」；
5) 「成型日期 + 龄期 = 试验日期」容差 0 天，龄期只解析“天/日/d”与可整除的“小时”，
   无法解析时该规则跳过；
6) label 固定为「原始记录日期逻辑性审核」，无原始记录时输出空字符串。
"""
import json
from types import SimpleNamespace
from typing import Any, Dict, List

from graphs.nodes.origin_date_logic_audit_node import origin_date_logic_audit_node
from graphs.nodes.summary_audit_node import _parse_origin_date_audit
from graphs.state import OriginBaseDataItem, OriginDateLogicAuditInput

_TOP_KEYS = {"label", "status", "fileItem"}
_FILE_KEYS = {"fileIndex", "fileName", "itemStatus", "details"}
_DETAIL_KEYS = {"index", "reviewContent", "reviewValue", "subStatus", "summary"}

_AGE_RULE_NAME = "成型日期加龄期等于试验日期"


def _run(files: List[Dict[str, Any]]) -> str:
    """传入每份原始记录的结构化日期，返回节点输出的 originDateAudit 原文"""
    origin_base: List[OriginBaseDataItem] = [
        OriginBaseDataItem(fileIndex=index + 1, fileName=f"origin_{index + 1}.pdf", fileData=data)
        for index, data in enumerate(files)
    ]
    output = origin_date_logic_audit_node(
        OriginDateLogicAuditInput(originBaseData=origin_base),
        {},
        SimpleNamespace(context=None),
    )
    return output.originDateAudit


def test_origin_date_logic_pass_with_single_detection_date() -> None:
    """检测日期为单点时：试验日期≤检测日期、检测日期≤记录日期、试验日期≤记录日期、成型+龄期=试验日期"""
    payload: Dict[str, Any] = json.loads(
        _run(
            [
                {
                    "formDate": "2024-01-01",
                    "ageDate": "2d",
                    "testDate": "2024-01-03",
                    "detectionDate": "2024-01-04",
                    "recordDate": "2024-01-05",
                }
            ]
        )
    )
    assert set(payload.keys()) == _TOP_KEYS
    assert payload["label"] == "原始记录日期逻辑性审核"
    assert payload["status"] == "通过"
    file_item: Dict[str, Any] = payload["fileItem"][0]
    assert set(file_item.keys()) == _FILE_KEYS
    assert file_item["itemStatus"] == "通过"
    details: List[Dict[str, Any]] = file_item["details"]
    assert [item["index"] for item in details] == [1, 2, 3, 4]
    assert all(set(item.keys()) == _DETAIL_KEYS for item in details)
    assert all(item["subStatus"] == "通过" for item in details)
    assert all(item["summary"] == "日期先后逻辑符合要求" for item in details)
    assert [item["reviewContent"] for item in details] == [
        "试验日期不晚于检测日期",
        "检测日期不晚于记录日期",
        "试验日期不晚于记录日期",
        _AGE_RULE_NAME,
    ]
    assert details[0]["reviewValue"] == "试验日期2024-01-03，检测日期2024-01-04"
    assert details[3]["reviewValue"] == "成型日期2024-01-01，龄期2d，推算试验日期2024-01-03，试验日期2024-01-03"


def test_origin_date_logic_pass_with_detection_range() -> None:
    """检测日期为时间段时：试验日期落在检测区间内 + 区间自洽 + 不晚于记录日期"""
    payload: Dict[str, Any] = json.loads(
        _run(
            [
                {
                    "testDate": "2024-03-02",
                    "detectionStartDate": "2024-03-01",
                    "detectionEndDate": "2024-03-03",
                    "recordDate": "2024-03-04",
                }
            ]
        )
    )
    assert payload["status"] == "通过"
    details: List[Dict[str, Any]] = payload["fileItem"][0]["details"]
    assert [item["reviewContent"] for item in details] == [
        "试验日期不早于检测开始日期",
        "试验日期不晚于检测结束日期",
        "检测开始日期不晚于检测结束日期",
        "检测结束日期不晚于记录日期",
        "试验日期不晚于记录日期",
    ]
    assert details[0]["reviewValue"] == "检测开始日期2024-03-01，试验日期2024-03-02"


def test_origin_date_logic_out_of_range_fail() -> None:
    """试验日期早于检测开始日期 → 不通过，reviewValue/summary 不标注来源"""
    payload: Dict[str, Any] = json.loads(
        _run(
            [
                {
                    "testDate": "2024-02-01",
                    "detectionStartDate": "2024-03-01",
                    "detectionEndDate": "2024-03-05",
                }
            ]
        )
    )
    assert payload["status"] == "不通过"
    file_item: Dict[str, Any] = payload["fileItem"][0]
    assert file_item["itemStatus"] == "不通过"
    details: List[Dict[str, Any]] = file_item["details"]
    assert details[0]["reviewContent"] == "试验日期不早于检测开始日期"
    assert details[0]["subStatus"] == "不通过"
    assert "晚于" in details[0]["summary"]
    assert "不符合" in details[0]["summary"]
    assert "原始记录" not in details[0]["reviewValue"]
    assert "原始记录" not in details[0]["summary"]


def test_origin_date_logic_age_mismatch_fail() -> None:
    """成型日期 + 龄期 ≠ 试验日期（相差 1 天）→ 不通过并给出推算值与差值"""
    payload: Dict[str, Any] = json.loads(
        _run([{"formDate": "2024-03-01", "ageDate": "28d", "testDate": "2024-03-30"}])
    )
    assert payload["status"] == "不通过"
    details: List[Dict[str, Any]] = payload["fileItem"][0]["details"]
    age_detail: Dict[str, Any] = [item for item in details if item["reviewContent"] == _AGE_RULE_NAME][0]
    assert age_detail["subStatus"] == "不通过"
    assert "2024-03-29" in age_detail["reviewValue"]
    assert "相差 1 天" in age_detail["summary"]


def test_origin_date_logic_age_leap_year_pass() -> None:
    """跨闰月计算正确：2024-02-01 + 28 天 = 2024-02-29（28天 可解析）"""
    payload: Dict[str, Any] = json.loads(
        _run([{"formDate": "2024-02-01", "ageDate": "28天", "testDate": "2024-02-29"}])
    )
    assert payload["status"] == "通过"
    details: List[Dict[str, Any]] = payload["fileItem"][0]["details"]
    assert details[0]["reviewContent"] == _AGE_RULE_NAME
    assert details[0]["subStatus"] == "通过"


def test_origin_date_logic_age_unsupported_unit_skipped() -> None:
    """龄期单位不支持（90min）→ 成型日期与龄期规则跳过，不判不通过"""
    payload: Dict[str, Any] = json.loads(
        _run([{"formDate": "2024-03-01", "ageDate": "90min", "testDate": "2024-03-30"}])
    )
    assert payload["status"] == "通过"
    details: List[Dict[str, Any]] = payload["fileItem"][0]["details"]
    assert details == []


def test_origin_date_logic_age_hours_divisible() -> None:
    """龄期 48h 折算为 2 天参与比对"""
    payload: Dict[str, Any] = json.loads(
        _run([{"formDate": "2024-03-01", "ageDate": "48h", "testDate": "2024-03-03"}])
    )
    assert payload["status"] == "通过"
    details: List[Dict[str, Any]] = payload["fileItem"][0]["details"]
    assert details[0]["reviewContent"] == _AGE_RULE_NAME


def test_origin_date_logic_missing_dates_skipped() -> None:
    """缺少成型日期/龄期 → 只判可比规则，缺失规则不出现"""
    payload: Dict[str, Any] = json.loads(
        _run([{"testDate": "2024-01-03", "detectionDate": "2024-01-04", "recordDate": "2024-01-05"}])
    )
    details: List[Dict[str, Any]] = payload["fileItem"][0]["details"]
    assert [item["reviewContent"] for item in details] == [
        "试验日期不晚于检测日期",
        "检测日期不晚于记录日期",
        "试验日期不晚于记录日期",
    ]
    assert [item["index"] for item in details] == [1, 2, 3]


def test_origin_date_logic_legacy_range_fields_ignored() -> None:
    """已废弃的 testStartDate/testEndDate 不再参与审核：无可判定规则时判通过且 details 为空"""
    payload: Dict[str, Any] = json.loads(
        _run([{"testStartDate": "2024-03-01", "testEndDate": "2024-02-01"}])
    )
    assert payload["status"] == "通过"
    file_item: Dict[str, Any] = payload["fileItem"][0]
    assert file_item["itemStatus"] == "通过"
    assert file_item["details"] == []


def test_origin_date_logic_each_file_independent() -> None:
    """逐份审核：每份只审自身日期链，不跨文件合并，顶层取各份最差结论"""
    payload: Dict[str, Any] = json.loads(
        _run(
            [
                {"testDate": "2024-01-03", "detectionDate": "2024-01-04"},
                {"testDate": "2024-05-01", "detectionStartDate": "2024-05-02"},
            ]
        )
    )
    assert payload["status"] == "不通过"
    file_items: List[Dict[str, Any]] = payload["fileItem"]
    assert len(file_items) == 2
    assert file_items[0]["itemStatus"] == "通过"
    assert file_items[1]["itemStatus"] == "不通过"
    assert file_items[0]["details"][0]["reviewValue"] == "试验日期2024-01-03，检测日期2024-01-04"
    assert file_items[1]["details"][0]["reviewValue"] == "检测开始日期2024-05-02，试验日期2024-05-01"


def test_origin_date_logic_without_dates_is_pass() -> None:
    """该份原始记录没有可比日期时 details 为空、判通过"""
    payload: Dict[str, Any] = json.loads(_run([{"testDate": ""}]))
    assert payload["status"] == "通过"
    file_item: Dict[str, Any] = payload["fileItem"][0]
    assert file_item["itemStatus"] == "通过"
    assert file_item["details"] == []


def test_origin_date_logic_no_origin_files_empty() -> None:
    """未提供原始记录时不输出审核结果"""
    assert _run([]) == ""


def test_summary_parses_origin_date_details() -> None:
    """汇总侧按 details 契约统计问题，并带文件定位前缀"""
    raw = _run([{"testDate": "2024-02-01", "detectionStartDate": "2024-03-01"}])
    parsed = _parse_origin_date_audit(raw)
    assert parsed["status"] == "不通过"
    assert len(parsed["issues"]) == 1
    assert parsed["issues"][0].startswith("第1份《origin_1.pdf》")
    assert "试验日期不早于检测开始日期" in parsed["issues"][0]

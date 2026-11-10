"""原始记录日期逻辑审核节点（origin_date_logic_audit）行为约束

覆盖：
1) 逐份审核每份原始记录**自身**的日期链，只读取该份 fileData 的 testStartDate/testEndDate/testDate/recordDate；
2) 不引用报告日期、不引用委托单日期、不跨文件合并（各份结论相互独立）；
3) 输出契约：label + status + fileItem[{fileIndex,fileName,itemStatus,details[index,reviewContent,reviewValue,subStatus,summary]}]，
   details 全量含通过项，reviewValue/summary 不标注日期来源；
4) 规则两端日期都能解析才审核，缺失规则直接跳过；一份内无可比规则 details 为空、判「通过」；
5) label 固定为「原始记录日期逻辑性审核」，无原始记录时输出空字符串。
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


def test_origin_date_logic_pass() -> None:
    """单份原始记录日期链自洽时判通过，details 全量列出 4 条规则"""
    payload: Dict[str, Any] = json.loads(
        _run(
            [
                {
                    "testStartDate": "2024-01-01",
                    "testEndDate": "2024-01-02",
                    "testDate": "2024-01-03",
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
    assert len(details) == 4
    assert [item["index"] for item in details] == [1, 2, 3, 4]
    assert all(set(item.keys()) == _DETAIL_KEYS for item in details)
    assert all(item["subStatus"] == "通过" for item in details)
    assert all(item["summary"] == "日期先后逻辑符合要求" for item in details)
    assert details[0]["reviewContent"] == "试验开始日期不晚于试验结束日期"
    assert details[0]["reviewValue"] == "试验开始日期2024-01-01，试验结束日期2024-01-02"


def test_origin_date_logic_fail_only_uses_own_dates() -> None:
    """日期链倒挂判不通过，reviewValue/summary 只给日期值、不标注来源"""
    payload: Dict[str, Any] = json.loads(
        _run(
            [
                {
                    "testStartDate": "2024-03-01",
                    "testEndDate": "2024-02-01",
                }
            ]
        )
    )
    assert payload["status"] == "不通过"
    file_item: Dict[str, Any] = payload["fileItem"][0]
    assert file_item["itemStatus"] == "不通过"
    details: List[Dict[str, Any]] = file_item["details"]
    assert details[0]["reviewContent"] == "试验开始日期不晚于试验结束日期"
    assert details[0]["reviewValue"] == "试验开始日期2024-03-01，试验结束日期2024-02-01"
    assert details[0]["subStatus"] == "不通过"
    assert "晚于" in details[0]["summary"]
    assert "不符合" in details[0]["summary"]
    assert "原始记录" not in details[0]["reviewValue"]
    assert "原始记录" not in details[0]["summary"]


def test_origin_date_logic_each_file_independent() -> None:
    """逐份审核：每份只审自身日期链，不跨文件合并，顶层取各份最差结论"""
    payload: Dict[str, Any] = json.loads(
        _run(
            [
                {"testStartDate": "2024-01-01", "testEndDate": "2024-01-02"},
                {"testStartDate": "2024-05-01", "testEndDate": "2024-04-01"},
            ]
        )
    )
    assert payload["status"] == "不通过"
    file_items: List[Dict[str, Any]] = payload["fileItem"]
    assert len(file_items) == 2
    assert file_items[0]["itemStatus"] == "通过"
    assert file_items[1]["itemStatus"] == "不通过"
    assert file_items[0]["details"][0]["reviewValue"] == "试验开始日期2024-01-01，试验结束日期2024-01-02"
    assert file_items[1]["details"][0]["reviewValue"] == "试验开始日期2024-05-01，试验结束日期2024-04-01"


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
    raw = _run([{"testStartDate": "2024-03-01", "testEndDate": "2024-02-01"}])
    parsed = _parse_origin_date_audit(raw)
    assert parsed["status"] == "不通过"
    assert len(parsed["issues"]) == 1
    assert parsed["issues"][0].startswith("第1份《origin_1.pdf》")
    assert "试验开始日期不晚于试验结束日期" in parsed["issues"][0]

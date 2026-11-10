"""原始记录日期逻辑审核节点（origin_date_logic_audit）行为约束

覆盖：
1) 逐份审核每份原始记录**自身**的日期链，只读取该份 fileData 的 testStartDate/testEndDate/testDate/recordDate；
2) 不引用报告日期、不引用委托单日期、不跨文件合并（各份结论相互独立）；
3) 规则两端日期都能解析才审核，缺失规则直接跳过；一份内无可比规则判「通过」；
4) label 固定为「原始记录日期逻辑性审核」，无原始记录时输出空字符串。
"""
import json
from types import SimpleNamespace
from typing import Any, Dict, List

from graphs.nodes.origin_date_logic_audit_node import origin_date_logic_audit_node
from graphs.state import OriginBaseDataItem, OriginDateLogicAuditInput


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
    """单份原始记录日期链自洽时判通过，规则数按可取到的日期收敛"""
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
    assert payload["label"] == "原始记录日期逻辑性审核"
    assert payload["status"] == "通过"
    file_item: Dict[str, Any] = payload["fileItem"][0]
    assert file_item["itemStatus"] == "通过"
    assert [rule["id"] for rule in file_item["rules"]] == ["O1", "O2", "O3", "O4"]
    assert all(rule["status"] == "通过" for rule in file_item["rules"])


def test_origin_date_logic_fail_only_uses_own_dates() -> None:
    """日期链倒挂判不通过，且 audited_dates 只来自该份原始记录自身"""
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
    assert file_item["audited_dates"] == {"试验开始日期": "2024-03-01", "试验结束日期": "2024-02-01"}
    assert set(file_item["date_sources"].values()) == {"原始记录"}
    failed: List[Dict[str, Any]] = [r for r in file_item["rules"] if r["status"] == "不通过"]
    assert [rule["id"] for rule in failed] == ["O1"]
    assert "核实" in file_item["suggestions"]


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
    assert file_items[0]["audited_dates"] == {
        "试验开始日期": "2024-01-01",
        "试验结束日期": "2024-01-02",
    }
    assert file_items[1]["audited_dates"] == {
        "试验开始日期": "2024-05-01",
        "试验结束日期": "2024-04-01",
    }


def test_origin_date_logic_without_dates_is_pass() -> None:
    """该份原始记录没有可用日期时判通过并说明原因"""
    payload: Dict[str, Any] = json.loads(_run([{"testDate": ""}]))
    assert payload["status"] == "通过"
    file_item: Dict[str, Any] = payload["fileItem"][0]
    assert file_item["itemStatus"] == "通过"
    assert file_item["rules"] == []
    assert "未从该份原始记录中提取到可审核的日期" in file_item["tsummary"]


def test_origin_date_logic_no_origin_files_empty() -> None:
    """未提供原始记录时不输出审核结果"""
    assert _run([]) == ""

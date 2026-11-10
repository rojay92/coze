"""审核节点：原始记录日期逻辑审核（逐份审核每份原始记录**自身**的日期链）

取值口径：只读取每份原始记录自己的结构化数据（`originBaseData[].fileData`）中的
`testStartDate` / `testEndDate` / `testDate` / `recordDate`，不引用报告日期、不引用委托单日期，
也不跨文件合并，因此与「报告日期逻辑审核」的结论不重复。
审核规则按该份原始记录实际能取到的日期动态适配：只有规则两端日期都能解析的规则才纳入审核，
缺失的规则直接跳过；一份原始记录内没有可比较的日期组合时判「通过」并说明原因。
"""
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import (
    OriginBaseDataItem,
    OriginDateLogicAuditInput,
    OriginDateLogicAuditOutput,
)
from graphs.nodes._file_item import build_grouped_result
from graphs.nodes._audit_utils import first_str
from graphs.nodes._date_audit_helper import audit_rules

logger = logging.getLogger(__name__)

# 逐份原始记录自身的日期链规则：(编号, 名称, 左侧键, 右侧键, 期望关系)
_ORIGIN_RULES: Tuple[Tuple[str, str, str, str, str], ...] = (
    ("O1", "试验开始日期不晚于试验结束日期", "testStartDate", "testEndDate", "试验开始日期≤试验结束日期"),
    ("O2", "试验开始日期不晚于检测日期", "testStartDate", "testDate", "试验开始日期≤检测日期"),
    ("O3", "试验结束日期不晚于检测日期", "testEndDate", "testDate", "试验结束日期≤检测日期"),
    ("O4", "检测日期不晚于记录日期", "testDate", "recordDate", "检测日期≤记录日期"),
)

# 输出变量 originDateAudit 的固定标签（输出变量属性）
_OUTPUT_LABEL: str = "原始记录日期逻辑性审核"

_DATE_KEYS: Tuple[str, ...] = ("testStartDate", "testEndDate", "testDate", "recordDate")


def _origin_details(file_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """审核单份原始记录自身的日期链，返回该份的编号明细（全量，含通过项）"""
    date_value: Dict[str, str] = {
        key: first_str(file_data.get(key)) for key in _DATE_KEYS
    }
    date_source: Dict[str, str] = {
        key: ("原始记录" if value else "") for key, value in date_value.items()
    }
    conclusion: Dict[str, Any] = audit_rules(
        date_value, date_source, _ORIGIN_RULES, "该份原始记录", "该份原始记录", with_source=False
    )

    details: List[Dict[str, Any]] = []
    raw_rules: Any = conclusion.get("rules")
    if not isinstance(raw_rules, list):
        return details
    for rule in raw_rules:
        if not isinstance(rule, dict):
            continue
        sub_status: str = "通过" if first_str(rule.get("status")) == "通过" else "不通过"
        summary: str = first_str(rule.get("summary"))
        if not summary:
            summary = "日期先后逻辑符合要求" if sub_status == "通过" else "日期先后逻辑不成立"
        details.append(
            {
                "index": len(details) + 1,
                "reviewContent": first_str(rule.get("name")),
                "reviewValue": first_str(rule.get("actual")),
                "subStatus": sub_status,
                "summary": summary,
            }
        )
    return details


def origin_date_logic_audit_node(
    state: OriginDateLogicAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OriginDateLogicAuditOutput:
    """
    title: 原始记录日期逻辑审核
    desc: 逐份读取 originBaseData 中每份原始记录自身的 testStartDate/testEndDate/testDate/recordDate，只审核该份记录内部的日期链（试验开始≤试验结束、试验开始≤检测日期、试验结束≤检测日期、检测日期≤记录日期），不引用报告日期与委托单日期、不跨文件合并；规则两端日期都能解析才审核，缺失规则跳过，一份内无可比规则判「通过」；按文件分组输出 originDateAudit（JSON 字符串：label=原始记录日期逻辑性审核 + status(各份最差) + fileItem[{fileIndex,fileName,itemStatus,details:[{index,reviewContent,reviewValue,subStatus,summary}]}]，details 全量含通过项，reviewValue/summary 不标注日期来源）；无原始记录时输出空字符串
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not items:
        logger.info("原始记录日期逻辑审核：未提供原始记录，不输出审核结果")
        return OriginDateLogicAuditOutput(originDateAudit="")

    file_items: List[Dict[str, Any]] = []
    for item in items:
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        details: List[Dict[str, Any]] = _origin_details(file_data)
        item_status: str = (
            "不通过"
            if any(detail.get("subStatus") == "不通过" for detail in details)
            else "通过"
        )
        file_items.append(
            {
                "fileIndex": item.fileIndex,
                "fileName": item.fileName,
                "itemStatus": item_status,
                "details": details,
            }
        )

    logger.info(
        "原始记录日期逻辑审核完成：共 %d 份，各份结论 %s",
        len(items),
        [row.get("itemStatus") for row in file_items],
    )
    return OriginDateLogicAuditOutput(
        originDateAudit=build_grouped_result(_OUTPUT_LABEL, file_items)
    )

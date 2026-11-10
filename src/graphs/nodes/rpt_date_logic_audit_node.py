"""审核节点：报告日期逻辑审核（委托日期 / 成型日期 / 收样日期 / 试验日期 / 报告日期的先后逻辑关系）

取值口径：**只用三份结构化数据取数**（报告 `reportData`、原始记录 `originRecordData`、委托单 `entrustData`），
按「报告 > 原始记录 > 委托单」的优先级补全各日期键，不读取报告正文。
审核规则按实际能取到的日期动态适配：只有规则两端日期都能解析成功的规则才纳入审核，
缺失/无法解析的规则直接跳过；一条可比规则都没有时判「通过」并说明原因。
"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import OriginBaseDataItem, RptDateLogicAuditInput, RptDateLogicAuditOutput
from graphs.nodes._file_item import build_grouped_result
from graphs.nodes._audit_utils import first_str
from graphs.nodes._date_audit_helper import audit_rules, pick

logger = logging.getLogger(__name__)

# (规则编号, 规则名称, 左侧日期键, 右侧日期键, 期望关系描述)
_RULES: Tuple[Tuple[str, str, str, str, str], ...] = (
    ("R1", "成型日期不晚于报告日期", "formDate", "reportDate", "成型日期≤报告日期"),
    ("R2", "收样日期不晚于报告日期", "receiveDate", "reportDate", "收样日期≤报告日期"),
    ("R3", "试验日期不晚于报告日期", "testDate", "reportDate", "试验日期≤报告日期"),
    ("R4", "成型日期不晚于收样日期", "formDate", "receiveDate", "成型日期≤收样日期"),
    ("R5", "收样日期不晚于试验日期", "receiveDate", "testDate", "收样日期≤试验日期"),
    ("R6", "委托日期不晚于收样日期", "entrustDate", "receiveDate", "委托日期≤收样日期"),
    ("R7", "委托日期不晚于试验日期", "entrustDate", "testDate", "委托日期≤试验日期"),
    ("R8", "委托日期不晚于报告日期", "entrustDate", "reportDate", "委托日期≤报告日期"),
)

# 输出变量 rptDateAudit 的固定标签（输出变量属性）
_OUTPUT_LABEL: str = "报告日期逻辑性审核"


def _audit_dates(
    sd: Dict[str, Any],
    ed: Dict[str, Any],
    od: Dict[str, Any],
) -> Dict[str, Any]:
    """对一组（报告/委托单 + 单份原始记录）数据执行日期逻辑审核，返回该份结论"""
    # 委托日期：委托单 entrustDate
    entrust_date, entrust_src = pick((("委托单", first_str(ed.get("entrustDate"), ed.get("委托日期"))),))
    # 成型日期：报告 formDate > 委托单 moldingDate
    form_date, form_src = pick(
        (("报告", first_str(sd.get("formDate"))), ("委托单", first_str(ed.get("moldingDate"))))
    )
    # 收样日期：报告 receiveDate > 委托单 sampleReceiveTime
    receive_date, receive_src = pick(
        (("报告", first_str(sd.get("receiveDate"))), ("委托单", first_str(ed.get("sampleReceiveTime"))))
    )
    # 试验/检测日期：报告 testDate > 该份原始记录 testDate > 该份原始记录 testStartDate
    test_date, test_src = pick(
        (
            ("报告", first_str(sd.get("testDate"))),
            ("原始记录", first_str(od.get("testDate"), od.get("testStartDate"))),
        )
    )
    # 报告日期只可能来自报告
    report_date, report_src = pick((("报告", first_str(sd.get("reportDate"), sd.get("issueDate"))),))

    date_value: Dict[str, str] = {
        "entrustDate": entrust_date,
        "formDate": form_date,
        "receiveDate": receive_date,
        "testDate": test_date,
        "reportDate": report_date,
    }
    date_source: Dict[str, str] = {
        "entrustDate": entrust_src,
        "formDate": form_src,
        "receiveDate": receive_src,
        "testDate": test_src,
        "reportDate": report_src,
    }
    return audit_rules(date_value, date_source, _RULES, "三份数据", "报告、原始记录、委托单")


def rpt_date_logic_audit_node(
    state: RptDateLogicAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptDateLogicAuditOutput:
    """
    title: 报告日期逻辑审核
    desc: 只用 reportData、entrustData 与 originBaseData 中各份原始记录的结构化数据取委托日期/成型日期/收样日期/试验日期/报告日期（报告优先、其次该份原始记录、再次委托单，不读报告正文）；对每一份原始记录单独审核日期逻辑，结果不跨文件合并，按文件分组输出 rptDateAudit（JSON 字符串：label=报告日期逻辑性审核 + status(各份最差) + fileItem[{fileIndex,fileName,itemStatus,audited_dates,date_sources,rules,suggestions,tsummary}]）；只有规则两端日期都可解析时才审核，缺失的规则直接跳过，一份内无可比规则时该份判「通过」；无原始记录时按报告+委托单审核一次且 fileItem 为空
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    ed: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}

    items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not items:
        single: Dict[str, Any] = _audit_dates(sd, ed, {})
        payload_absent: Dict[str, Any] = {
            "label": _OUTPUT_LABEL,
            "status": single.get("status", ""),
            "audited_dates": single.get("audited_dates", {}),
            "date_sources": single.get("date_sources", {}),
            "rules": single.get("rules", []),
            "suggestions": single.get("suggestions", "无"),
            "tsummary": single.get("tsummary", ""),
            "fileItem": [],
        }
        logger.info("报告日期逻辑审核完成（无原始记录）：status=%s", payload_absent.get("status"))
        return RptDateLogicAuditOutput(rptDateAudit=json.dumps(payload_absent, ensure_ascii=False))

    file_items: List[Dict[str, Any]] = []
    for item in items:
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        conclusion: Dict[str, Any] = _audit_dates(sd, ed, file_data)
        conclusion["fileIndex"] = item.fileIndex
        conclusion["fileName"] = item.fileName
        conclusion["itemStatus"] = str(conclusion.get("status", "") or "")
        file_items.append(conclusion)

    logger.info(
        "报告日期逻辑审核完成：共 %d 份，各份结论 %s",
        len(items),
        [row.get("itemStatus") for row in file_items],
    )
    return RptDateLogicAuditOutput(rptDateAudit=build_grouped_result(_OUTPUT_LABEL, file_items))

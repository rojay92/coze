"""审核节点：报告日期逻辑审核（拿报告的日期逐份与每份原始记录的日期做先后逻辑比对）

取值口径：**只用三份结构化数据取数**（报告 `reportData`、各份原始记录 `originBaseData[].fileData`、
委托单 `entrustData`），不读取报告正文。成型日期/收样日期/委托日期/报告日期来自报告（缺失时回落委托单），
试验日期优先取**该份原始记录**的 `testDate`（该份缺失时才回落报告的 `testDate`），
因此每份原始记录的比对结论彼此独立。

检测日期只来自报告：单点 `detectionDate` 与时间段 `detectionStartDate`/`detectionEndDate` 互斥，
时间段时追加 R13-R18，单点时追加 R9-R12，公共规则 R1-R8 始终参与。

审核规则按实际能取到的日期动态适配：只有规则两端日期都能解析成功的规则才纳入审核，
缺失/无法解析的规则直接跳过；一份可比规则都没有时顶层仍判「通过」。
输出 `rptDateAudit` 为扁平 details 结构（label + status + details），多份原始记录的明细按序号连续拼接，
`reviewValue` 中来源于原始记录的日期会标注 `（原始记录《文件名》）`。
"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import OriginBaseDataItem, RptDateLogicAuditInput, RptDateLogicAuditOutput
from graphs.nodes._audit_utils import first_str
from graphs.nodes._date_audit_helper import (
    DateRule,
    audit_rules,
    pick,
    rules_to_details,
    safe_str,
    worst_detail_status,
)

logger = logging.getLogger(__name__)

# 公共规则 R1-R8：不依赖检测日期形态，始终参与审核
_RULES_COMMON: Tuple[DateRule, ...] = (
    ("R1", "成型日期不晚于报告日期", "formDate", "reportDate", "成型日期≤报告日期"),
    ("R2", "收样日期不晚于报告日期", "receiveDate", "reportDate", "收样日期≤报告日期"),
    ("R3", "试验日期不晚于报告日期", "testDate", "reportDate", "试验日期≤报告日期"),
    ("R4", "成型日期不晚于收样日期", "formDate", "receiveDate", "成型日期≤收样日期"),
    ("R5", "收样日期不晚于试验日期", "receiveDate", "testDate", "收样日期≤试验日期"),
    ("R6", "委托日期不晚于收样日期", "entrustDate", "receiveDate", "委托日期≤收样日期"),
    ("R7", "委托日期不晚于试验日期", "entrustDate", "testDate", "委托日期≤试验日期"),
    ("R8", "委托日期不晚于报告日期", "entrustDate", "reportDate", "委托日期≤报告日期"),
)

# 检测日期为「单点」时追加的规则（报告 detectionDate 非空）
_RULES_SINGLE: Tuple[DateRule, ...] = (
    ("R9", "试验日期不晚于检测日期", "testDate", "detectionDate", "试验日期≤检测日期"),
    ("R10", "检测日期不晚于报告日期", "detectionDate", "reportDate", "检测日期≤报告日期"),
    ("R11", "收样日期不晚于检测日期", "receiveDate", "detectionDate", "收样日期≤检测日期"),
    ("R12", "委托日期不晚于检测日期", "entrustDate", "detectionDate", "委托日期≤检测日期"),
)

# 检测日期为「时间段」时追加的规则（报告 detectionStartDate/EndDate 均非空）
_RULES_SPAN: Tuple[DateRule, ...] = (
    ("R13", "检测开始日期不晚于检测结束日期", "detectionStartDate", "detectionEndDate", "检测开始日期≤检测结束日期"),
    ("R14", "检测开始日期不晚于试验日期", "detectionStartDate", "testDate", "检测开始日期≤试验日期"),
    ("R15", "试验日期不晚于检测结束日期", "testDate", "detectionEndDate", "试验日期≤检测结束日期"),
    ("R16", "检测结束日期不晚于报告日期", "detectionEndDate", "reportDate", "检测结束日期≤报告日期"),
    ("R17", "收样日期不晚于检测开始日期", "receiveDate", "detectionStartDate", "收样日期≤检测开始日期"),
    ("R18", "委托日期不晚于检测开始日期", "entrustDate", "detectionStartDate", "委托日期≤检测开始日期"),
)

# 输出变量 rptDateAudit 的固定标签（输出变量属性）
_OUTPUT_LABEL: str = "报告日期逻辑性审核"


def _origin_source_label(file_name: str) -> str:
    """原始记录侧取值的来源标签：带文件名，便于在 reviewValue 中区分是哪一份记录"""
    name: str = safe_str(file_name)
    return f"原始记录《{name}》" if name else "原始记录"


def _select_rules(
    detect_start: str,
    detect_end: str,
    file_name: str = "",
) -> Tuple[DateRule, ...]:
    """按报告检测日期的形态选择规则子集：时间段 → R1-R8 + R13-R18；单点/缺失 → R1-R8 + R9-R12"""
    if detect_start and detect_end:
        return _RULES_COMMON + _RULES_SPAN
    if detect_start or detect_end:
        logger.warning(
            "报告日期逻辑审核：检测日期时间段只有一端（start=%s, end=%s，文件=%s），按单点规则审核",
            detect_start,
            detect_end,
            file_name or "-",
        )
    return _RULES_COMMON + _RULES_SINGLE


def _audit_dates(
    sd: Dict[str, Any],
    ed: Dict[str, Any],
    od: Dict[str, Any],
    file_name: str = "",
) -> Dict[str, Any]:
    """对一组（报告/委托单 + 单份原始记录）数据执行日期逻辑审核，返回该份规则明细"""
    origin_source: str = _origin_source_label(file_name)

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
    # 试验日期：该份原始记录 testDate 优先（逐份比对，试验日期只有单点），该份缺失时回落报告 testDate
    test_date, test_src = pick(
        (
            (origin_source, first_str(od.get("testDate"))),
            ("报告", first_str(sd.get("testDate"))),
        )
    )
    # 报告日期只可能来自报告
    report_date, report_src = pick((("报告", first_str(sd.get("reportDate"), sd.get("issueDate"))),))
    # 检测日期只来自报告：单点 detectionDate 与时间段 start/end 互斥（抽取侧已纠偏）
    detection_date, detection_src = pick((("报告", first_str(sd.get("detectionDate"))),))
    detect_start, detect_start_src = pick((("报告", first_str(sd.get("detectionStartDate"))),))
    detect_end, detect_end_src = pick((("报告", first_str(sd.get("detectionEndDate"))),))

    rules: Tuple[DateRule, ...] = _select_rules(detect_start, detect_end, file_name)

    date_value: Dict[str, str] = {
        "entrustDate": entrust_date,
        "formDate": form_date,
        "receiveDate": receive_date,
        "testDate": test_date,
        "reportDate": report_date,
        "detectionDate": detection_date,
        "detectionStartDate": detect_start,
        "detectionEndDate": detect_end,
    }
    date_source: Dict[str, str] = {
        "entrustDate": entrust_src,
        "formDate": form_src,
        "receiveDate": receive_src,
        "testDate": test_src,
        "reportDate": report_src,
        "detectionDate": detection_src,
        "detectionStartDate": detect_start_src,
        "detectionEndDate": detect_end_src,
    }
    return audit_rules(date_value, date_source, rules, "该份原始记录", "报告、该份原始记录、委托单")


def _build_payload(details: List[Dict[str, Any]]) -> str:
    """组装输出 JSON 字符串：label + status(取最差) + details"""
    payload: Dict[str, Any] = {
        "label": _OUTPUT_LABEL,
        "status": worst_detail_status(details),
        "details": details,
    }
    return json.dumps(payload, ensure_ascii=False)


def rpt_date_logic_audit_node(
    state: RptDateLogicAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptDateLogicAuditOutput:
    """
    title: 报告日期逻辑审核
    desc: 拿报告的日期逐份与每份原始记录的日期做先后逻辑比对。只用 reportData、entrustData 与 originBaseData 中各份原始记录的结构化数据取数（成型/收样/委托/报告日期取报告，缺失回落委托单；试验日期取该份原始记录，缺失回落报告；检测日期只取报告，单点 detectionDate 与时间段 detectionStartDate/detectionEndDate 互斥），不读报告正文；规则按形态动态启用：公共 R1-R8（成型/收样/试验/委托/报告），检测日期为单点时追加 R9-R12（试验≤检测、检测≤报告、收样≤检测、委托≤检测），时间段时追加 R13-R18（检测开始≤检测结束、检测开始≤试验、试验≤检测结束、检测结束≤报告、收样≤检测开始、委托≤检测开始）；只有规则两端日期都能解析才审核，缺失规则跳过；按文件逐份审核后把各份明细拼成一个扁平列表，输出 rptDateAudit（JSON 字符串：label=报告日期逻辑性审核 + status(通过/不通过，取最差) + details[{index 全局连续序号, reviewContent(日期逻辑规则名称), reviewValue(实际日期对，来源于原始记录时标注「原始记录《文件名》」), subStatus(通过/不通过), summary(不通过原因/通过说明)}]）；无原始记录时按报告+委托单审核一次并把明细放在顶层 details
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    ed: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}

    items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not items:
        conclusion: Dict[str, Any] = _audit_dates(sd, ed, {})
        details_absent: List[Dict[str, Any]] = rules_to_details(conclusion.get("rules"))
        logger.info(
            "报告日期逻辑审核完成（无原始记录）：status=%s，明细 %d 条",
            worst_detail_status(details_absent),
            len(details_absent),
        )
        return RptDateLogicAuditOutput(rptDateAudit=_build_payload(details_absent))

    details: List[Dict[str, Any]] = []
    for item in items:
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        file_name: str = first_str(item.fileName)
        conclusion_one: Dict[str, Any] = _audit_dates(sd, ed, file_data, file_name)
        details.extend(
            rules_to_details(conclusion_one.get("rules"), start_index=len(details) + 1)
        )

    status_text: str = worst_detail_status(details)
    logger.info(
        "报告日期逻辑审核完成：共 %d 份原始记录，明细 %d 条，status=%s",
        len(items),
        len(details),
        status_text,
    )
    return RptDateLogicAuditOutput(rptDateAudit=_build_payload(details))

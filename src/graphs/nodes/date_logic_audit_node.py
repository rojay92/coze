"""审核节点：日期逻辑审核（原始记录日期/报告出具日期/检测日期/委托日期逻辑）"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import DateLogicAuditInput, DateLogicAuditOutput
from graphs.nodes._audit_utils import first_str, build_result, parse_date

logger = logging.getLogger(__name__)


def date_logic_audit_node(state: DateLogicAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> DateLogicAuditOutput:
    """
    title: 日期逻辑审核
    desc: 用代码校验原始记录日期、检测日期、委托日期、报告出具日期之间的先后逻辑关系是否合理
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd = state.structuredData if isinstance(state.structuredData, dict) else {}
    esd = state.entrustStructuredData if isinstance(state.entrustStructuredData, dict) else {}
    osd = state.originalRecordStructuredData if isinstance(state.originalRecordStructuredData, dict) else {}

    report_date = first_str(sd.get("reportDate"))
    detect_date = first_str(osd.get("testDate")) or first_str(sd.get("testDate"))
    record_date = first_str(osd.get("recordDate")) or first_str(osd.get("recordDate"))
    entrust_date = first_str(esd.get("entrustDate")) or first_str(esd.get("commission_date"))

    issues: list = []
    suggestions: list = []
    checks: list = []

    # 时间轴顺序：委托日期 ≤ 检测/原始记录日期 ≤ 报告出具日期
    d_entrust = parse_date(entrust_date)
    d_detect = parse_date(detect_date) or parse_date(record_date)
    d_record = parse_date(record_date)
    d_report = parse_date(report_date)

    if d_entrust and d_report and d_entrust > d_report:
        issues.append(f"委托日期 {entrust_date} 晚于报告出具日期 {report_date}，日期逻辑异常")
        suggestions.append("核实委托日期与报告出具日期逻辑")

    if d_detect and d_report and d_detect > d_report:
        issues.append(f"检测日期 {detect_date} 晚于报告出具日期 {report_date}，日期逻辑异常")
        suggestions.append("核实检测日期与报告出具日期逻辑")

    if d_record and d_detect and d_record != d_detect:
        issues.append(f"原始记录日期 {record_date} 与检测日期 {detect_date} 不一致")
        suggestions.append("核实原始记录日期与检测日期是否应一致")

    if d_entrust and d_detect and d_entrust > d_detect:
        issues.append(f"委托日期 {entrust_date} 晚于检测日期 {detect_date}，日期逻辑异常")
        suggestions.append("核实委托日期与检测日期逻辑")

    checks.append({"时间项": "委托日期", "日期": entrust_date or "未解析", "status": "通过" if not (d_entrust and d_report and d_entrust > d_report) else "异常"})
    checks.append({"时间项": "检测/原始记录日期", "日期": (detect_date or record_date) or "未解析", "status": "通过" if not (d_detect and d_report and d_detect > d_report) else "异常"})
    checks.append({"时间项": "报告出具日期", "日期": report_date or "未解析", "status": "通过"})

    return DateLogicAuditOutput(dateLogicResult=build_result(len(issues) == 0, issues, suggestions, checks=checks))
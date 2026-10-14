"""审核节点：委托单交叉核对（代码实现，基于数据库结构化数据比对委托单与报告的一致性）"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import CommissionCrosscheckInput, CommissionCrosscheckOutput
from graphs.nodes._audit_utils import load_json, norm, first_str, build_result, norm_items, parse_date

logger = logging.getLogger(__name__)


def commission_crosscheck_node(state: CommissionCrosscheckInput, config: RunnableConfig, runtime: Runtime[Context]) -> CommissionCrosscheckOutput:
    """
    title: 委托单交叉核对
    desc: 基于数据库结构化数据，用代码比对报告与委托单的工程信息、参建单位、检测项目、检测依据、日期等是否一致
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd = state.structured_data if isinstance(state.structured_data, dict) else {}
    csd = state.commission_structured_data if isinstance(state.commission_structured_data, dict) else {}

    issues: list = []
    suggestions: list = []
    checks: list = []

    # 工程信息：工程名称
    _compare_field(checks, issues, suggestions, "工程名称",
                   first_str(sd.get("工程名称")), first_str(csd.get("工程名称")))

    # 检测机构 / 检测单位
    _compare_field(checks, issues, suggestions, "检测机构",
                   first_str(sd.get("检测机构")), first_str(csd.get("检测机构")))

    # 参数：单位（委托单位/施工单位/监理单位 的参建单位一致性）
    report_units = norm_items(sd.get("参建单位"))
    commission_units = norm_items(csd.get("参建单位"))
    if report_units and commission_units:
        missing = [u for u in report_units if not any(u in x or x in u for x in commission_units)]
        if missing:
            issues.append(f"报告中参建单位 {missing} 未在委托单中出现")
            suggestions.append("核实报告与委托单的参建单位信息一致性")
            checks.append({"比对项": "参建单位", "报告": "、".join(report_units), "委托单": "、".join(commission_units),
                           "status": "不一致", "detail": f"报告多出/缺失 {missing}"})
        else:
            checks.append({"比对项": "参建单位", "报告": "、".join(report_units), "委托单": "、".join(commission_units),
                           "status": "一致", "detail": "参建单位一致"})

    # 检测项目
    report_items = norm_items(sd.get("检测项目"))
    commission_items = norm_items(csd.get("检测项目"))
    if report_items and commission_items:
        missing = [u for u in report_items if not any(u in x or x in u for x in commission_items)]
        if missing:
            issues.append(f"报告检测项目 {missing} 未在委托单中体现")
            suggestions.append("核实报告检测项目与委托检测项目的一致性")
            checks.append({"比对项": "检测项目", "报告": "、".join(report_items), "委托单": "、".join(commission_items),
                           "status": "不一致", "detail": f"报告检测项目 {missing} 不在委托单中"})
        else:
            checks.append({"比对项": "检测项目", "报告": "、".join(report_items), "委托单": "、".join(commission_items),
                           "status": "一致", "detail": "检测项目一致"})

    # 检测依据
    report_basis = norm_items(sd.get("检测依据"))
    commission_basis = norm_items(csd.get("检测依据"))
    if report_basis and commission_basis:
        missing = [u for u in report_basis if not any(u in x or x in u for x in commission_basis)]
        if missing:
            issues.append(f"报告检测依据 {missing} 未在委托单中体现")
            suggestions.append("核实报告与委托单检测依据的一致性")
            checks.append({"比对项": "检测依据", "报告": "、".join(report_basis), "委托单": "、".join(commission_basis),
                           "status": "不一致", "detail": f"报告检测依据 {missing} 不在委托单中"})
        else:
            checks.append({"比对项": "检测依据", "报告": "、".join(report_basis), "委托单": "、".join(commission_basis),
                           "status": "一致", "detail": "检测依据一致"})

    # 日期逻辑：委托(委)日期应不晚于报告日期
    commission_date = first_str(csd.get("委托日期"))
    report_date = first_str(sd.get("报告日期"))
    if commission_date and report_date:
        cdt = parse_date(commission_date)
        rdt = parse_date(report_date)
        if cdt and rdt and cdt > rdt:
            issues.append(f"委托日期 {commission_date} 晚于报告日期 {report_date}，日期逻辑异常")
            suggestions.append("核实委托日期与报告日期逻辑")
            checks.append({"比对项": "日期逻辑", "委托日期": commission_date, "报告日期": report_date,
                           "status": "不一致", "detail": "委托日期晚于报告日期"})
        else:
            checks.append({"比对项": "日期逻辑", "委托日期": commission_date, "报告日期": report_date,
                           "status": "一致", "detail": "委托日期早于/等于报告日期"})

    # 委托编号一致性
    report_commission_no = first_str(sd.get("委托编号"))
    commission_no = first_str(csd.get("委托编号"))
    if report_commission_no and commission_no and norm(report_commission_no) != norm(commission_no):
        issues.append(f"报告委托编号 {report_commission_no} 与委托单编号 {commission_no} 不一致")
        suggestions.append("核实报告与委托单的委托编号一致性")
        checks.append({"比对项": "委托编号", "报告": report_commission_no, "委托单": commission_no,
                       "status": "不一致", "detail": "委托编号不一致"})

    passed = len(issues) == 0
    return CommissionCrosscheckOutput(commission_result=build_result(passed, issues, suggestions, checks=checks))


def _compare_field(checks, issues, suggestions, name, report_val, comm_val):
    """通用单值字段一致性比对"""
    if report_val and comm_val:
        if norm(report_val) != norm(comm_val):
            issues.append(f"{name}不一致：报告[{report_val}] 委托单[{comm_val}]")
            suggestions.append(f"核实报告与委托单{name}的一致性")
            checks.append({"比对项": name, "报告": report_val, "委托单": comm_val, "status": "不一致",
                           "detail": f"{name}不一致"})
        else:
            checks.append({"比对项": name, "报告": report_val, "委托单": comm_val, "status": "一致", "detail": "一致"})
    elif report_val and not comm_val:
        checks.append({"比对项": name, "报告": report_val, "委托单": "未解析", "status": "待确认", "detail": "委托单未能解析该字段"})
    elif not report_val and comm_val:
        checks.append({"比对项": name, "报告": "未解析", "委托单": comm_val, "status": "待确认", "detail": "报告未能解析该字段"})
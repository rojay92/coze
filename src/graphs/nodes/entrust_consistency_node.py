"""审核节点：委托单一致性审核（代码实现，基于结构化数据比对委托单与报告的一致性）"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import EntrustConsistencyInput, EntrustConsistencyOutput
from graphs.nodes._audit_utils import norm, first_str, build_result, norm_items

logger = logging.getLogger(__name__)


def entrust_consistency_node(state: EntrustConsistencyInput, config: RunnableConfig, runtime: Runtime[Context]) -> EntrustConsistencyOutput:
    """
    title: 委托单一致性审核
    desc: 基于数据库结构化数据，用代码比对报告与委托单的工程信息、参建单位、检测项目、检测依据、委托编号等是否一致
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    if not state.entrust_text or not state.entrust_text.strip():
        return EntrustConsistencyOutput(entrust_result=build_result(True, [], [], checks=[], skipped=True, reason="未携带委托单或委托单内容为空，已跳过委托单一致性审核"))

    sd = state.structured_data if isinstance(state.structured_data, dict) else {}
    esd = state.entrust_structured_data if isinstance(state.entrust_structured_data, dict) else {}

    issues: list = []
    suggestions: list = []
    checks: list = []

    _compare_field(checks, issues, suggestions, "工程名称",
                   first_str(sd.get("工程名称")), first_str(esd.get("工程名称")))

    _compare_field(checks, issues, suggestions, "检测机构",
                   first_str(sd.get("检测机构")), first_str(esd.get("检测机构")))

    # 参建单位一致性
    report_units = norm_items(sd.get("参建单位"))
    entrust_units = norm_items(esd.get("参建单位"))
    if report_units and entrust_units:
        missing = [u for u in report_units if not any(u in x or x in u for x in entrust_units)]
        if missing:
            issues.append(f"报告中参建单位 {missing} 未在委托单中出现")
            suggestions.append("核实报告与委托单的参建单位信息一致性")
            checks.append({"比对项": "参建单位", "报告": "、".join(report_units), "委托单": "、".join(entrust_units),
                           "status": "不一致", "detail": f"报告多出/缺失 {missing}"})
        else:
            checks.append({"比对项": "参建单位", "报告": "、".join(report_units), "委托单": "、".join(entrust_units),
                           "status": "一致", "detail": "参建单位一致"})

    # 检测项目一致性
    report_items = norm_items(sd.get("检测项目"))
    entrust_items = norm_items(esd.get("检测项目"))
    if report_items and entrust_items:
        missing = [u for u in report_items if not any(u in x or x in u for x in entrust_items)]
        if missing:
            issues.append(f"报告检测项目 {missing} 未在委托单中体现")
            suggestions.append("核实报告检测项目与委托检测项目的一致性")
            checks.append({"比对项": "检测项目", "报告": "、".join(report_items), "委托单": "、".join(entrust_items),
                           "status": "不一致", "detail": f"报告检测项目 {missing} 不在委托单中"})
        else:
            checks.append({"比对项": "检测项目", "报告": "、".join(report_items), "委托单": "、".join(entrust_items),
                           "status": "一致", "detail": "检测项目一致"})

    # 检测依据一致性
    report_basis = norm_items(sd.get("检测依据"))
    entrust_basis = norm_items(esd.get("检测依据"))
    if report_basis and entrust_basis:
        missing = [u for u in report_basis if not any(u in x or x in u for x in entrust_basis)]
        if missing:
            issues.append(f"报告检测依据 {missing} 未在委托单中体现")
            suggestions.append("核实报告与委托单检测依据的一致性")
            checks.append({"比对项": "检测依据", "报告": "、".join(report_basis), "委托单": "、".join(entrust_basis),
                           "status": "不一致", "detail": f"报告检测依据 {missing} 不在委托单中"})
        else:
            checks.append({"比对项": "检测依据", "报告": "、".join(report_basis), "委托单": "、".join(entrust_basis),
                           "status": "一致", "detail": "检测依据一致"})

    # 委托编号一致性
    report_commission_no = first_str(sd.get("委托编号"))
    entrust_no = first_str(esd.get("委托编号"))
    if report_commission_no and entrust_no and norm(report_commission_no) != norm(entrust_no):
        issues.append(f"报告委托编号 {report_commission_no} 与委托单编号 {entrust_no} 不一致")
        suggestions.append("核实报告与委托单的委托编号一致性")
        checks.append({"比对项": "委托编号", "报告": report_commission_no, "委托单": entrust_no,
                       "status": "不一致", "detail": "委托编号不一致"})

    passed = len(issues) == 0
    return EntrustConsistencyOutput(entrust_result=build_result(passed, issues, suggestions, checks=checks))


def _compare_field(checks, issues, suggestions, name, report_val, entrust_val):
    """通用单值字段一致性比对"""
    if report_val and entrust_val:
        if norm(report_val) != norm(entrust_val):
            issues.append(f"{name}不一致：报告[{report_val}] 委托单[{entrust_val}]")
            suggestions.append(f"核实报告与委托单{name}的一致性")
            checks.append({"比对项": name, "报告": report_val, "委托单": entrust_val, "status": "不一致",
                           "detail": f"{name}不一致"})
        else:
            checks.append({"比对项": name, "报告": report_val, "委托单": entrust_val, "status": "一致", "detail": "一致"})
    elif report_val and not entrust_val:
        checks.append({"比对项": name, "报告": report_val, "委托单": "未解析", "status": "待确认", "detail": "委托单未能解析该字段"})
    elif not report_val and entrust_val:
        checks.append({"比对项": name, "报告": "未解析", "委托单": entrust_val, "status": "待确认", "detail": "报告未能解析该字段"})
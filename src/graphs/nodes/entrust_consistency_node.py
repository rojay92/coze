"""审核节点：委托单一致性审核（代码实现，基于结构化数据比对委托单与报告的一致性）"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import EntrustConsistencyInput, EntrustConsistencyOutput
from graphs.nodes._audit_utils import norm, first_str, build_result, norm_items, has_content

logger = logging.getLogger(__name__)


def entrust_consistency_node(state: EntrustConsistencyInput, config: RunnableConfig, runtime: Runtime[Context]) -> EntrustConsistencyOutput:
    """
    title: 委托单一致性审核
    desc: 先判断委托单是否存在（LIMS 委托单结构化数据是否有有效内容），缺失时直接判不通过并给出补充建议；存在时基于数据库结构化数据，用代码比对报告与委托单的工程信息、参建单位、检测项目、检测依据、委托编号等是否一致
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd = state.reportData if isinstance(state.reportData, dict) else {}
    esd = state.entrustData if isinstance(state.entrustData, dict) else {}

    if not has_content(esd):
        checks = [{
            "比对项": "委托单",
            "报告": first_str(sd.get("reportNo")) or "-",
            "委托单": "未上传",
            "status": "不一致",
            "detail": "未取到委托单结构化数据，无法完成委托单交叉比对",
        }]
        return EntrustConsistencyOutput(entrustResult=build_result(
            False,
            ["委托单缺失，无法进行委托单一致性审核"],
            ["补充提交委托单资料"],
            checks=checks,
        ))

    issues: list = []
    suggestions: list = []
    checks: list = []

    _compare_field(checks, issues, suggestions, "工程名称",
                   first_str(sd.get("engName")), first_str(esd.get("projectName")))

    _compare_field(checks, issues, suggestions, "检测机构",
                   first_str(sd.get("testUnit")), first_str(esd.get("testUnit")))

    # 参建单位一致性（双向比对）
    _compare_list_field(
        checks, issues, suggestions, "参建单位",
        norm_items(sd.get("constructionUnits")), norm_items(esd.get("constructionUnits"))
    )

    # 检测项目一致性（双向比对）
    _compare_list_field(
        checks, issues, suggestions, "检测项目",
        norm_items(sd.get("archivesName")), norm_items(esd.get("archivesName"))
    )

    # 检测依据一致性（双向比对）
    _compare_list_field(
        checks, issues, suggestions, "检测依据",
        norm_items(sd.get("detectionStandards")), norm_items(esd.get("detectionStandards"))
    )

    # 委托编号一致性
    report_commission_no = first_str(sd.get("entrustNo"))
    entrust_no = first_str(esd.get("entrustNo"))
    if report_commission_no and entrust_no and norm(report_commission_no) != norm(entrust_no):
        issues.append(f"报告委托编号 {report_commission_no} 与委托单编号 {entrust_no} 不一致")
        suggestions.append("核实报告与委托单的委托编号一致性")
        checks.append({"比对项": "委托编号", "报告": report_commission_no, "委托单": entrust_no,
                       "status": "不一致", "detail": "委托编号不一致"})

    passed = len(issues) == 0
    return EntrustConsistencyOutput(entrustResult=build_result(passed, issues, suggestions, checks=checks))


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


def _compare_list_field(checks, issues, suggestions, name, report_items, entrust_items):
    """列表字段双向一致性比对：检查双方互相缺失的项"""
    report_items = report_items or []
    entrust_items = entrust_items or []
    if not report_items and not entrust_items:
        return
    # 单侧为空时无法比对，记为待确认，避免把整侧判为"未包含"从而误报不一致
    if report_items and not entrust_items:
        checks.append({
            "比对项": name,
            "报告": "、".join(report_items),
            "委托单": "未解析",
            "status": "待确认",
            "detail": f"委托单未能解析{name}，无法比对",
        })
        return
    if entrust_items and not report_items:
        checks.append({
            "比对项": name,
            "报告": "未解析",
            "委托单": "、".join(entrust_items),
            "status": "待确认",
            "detail": f"报告未能解析{name}，无法比对",
        })
        return

    report_only = [r for r in report_items if not any(r in e or e in r for e in entrust_items)]
    entrust_only = [e for e in entrust_items if not any(e in r or r in e for r in report_items)]

    if report_only or entrust_only:
        detail_parts: list = []
        if report_only:
            detail_parts.append(f"报告中存在委托单未包含的{name}：{report_only}")
        if entrust_only:
            detail_parts.append(f"委托单中存在报告未包含的{name}：{entrust_only}")
        issues.append(f"{name}不一致：{'；'.join(detail_parts)}")
        suggestions.append(f"核实报告与委托单{name}的一致性")
        checks.append({
            "比对项": name,
            "报告": "、".join(report_items) if report_items else "未解析",
            "委托单": "、".join(entrust_items) if entrust_items else "未解析",
            "status": "不一致",
            "detail": "；".join(detail_parts),
        })
    else:
        checks.append({
            "比对项": name,
            "报告": "、".join(report_items) if report_items else "未解析",
            "委托单": "、".join(entrust_items) if entrust_items else "未解析",
            "status": "一致",
            "detail": f"{name}一致",
        })
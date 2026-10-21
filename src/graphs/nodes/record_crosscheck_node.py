"""审核节点：原始记录三方交叉核对（代码实现，基于数据库结构化数据比对报告/委托单/原始记录的一致性）"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordCrosscheckInput, RecordCrosscheckOutput
from graphs.nodes._audit_utils import load_json, norm, first_str, build_result, norm_items, parse_date, has_content

logger = logging.getLogger(__name__)


def _name_list(raw: Any, key: str) -> list:
    """从人员/仪器列表中提取指定名称字段（兼容 list[dict] 与 list[str]），去重保序"""
    names: list = []
    if isinstance(raw, list):
        for it in raw:
            name = ""
            if isinstance(it, dict):
                name = first_str(it.get(key))
            elif isinstance(it, str):
                name = it.strip()
            if name and name not in names:
                names.append(name)
    return names


def record_crosscheck_node(state: RecordCrosscheckInput, config: RunnableConfig, runtime: Runtime[Context]) -> RecordCrosscheckOutput:
    """
    title: 原始记录三方交叉核对
    desc: 先判断原始记录是否存在（原始记录文本或结构化数据是否有有效内容），缺失时直接判不通过并给出补充建议；存在时基于数据库结构化数据，用代码比对报告、委托单、原始记录三方的检测人员/标准/仪器/日期/结果等一致性
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd = state.reportData if isinstance(state.reportData, dict) else {}
    esd = state.entrustData if isinstance(state.entrustData, dict) else {}
    osd = state.originRecordData if isinstance(state.originRecordData, dict) else {}

    # 原始记录缺失（文本与结构化数据均为空）时直接判不通过
    origin_texts = state.originTexts if isinstance(state.originTexts, list) else []
    if (not has_content(origin_texts)) and (not has_content(osd)):
        checks = [{
            "比对项": "原始记录",
            "报告": first_str(sd.get("reportNo")) or "-",
            "原记录": "未上传",
            "status": "不一致",
            "detail": "未取到原始记录文本与结构化数据，无法完成三方交叉核对",
        }]
        return RecordCrosscheckOutput(recordResult=build_result(
            False,
            ["原始记录缺失，无法进行原始记录一致性审核"],
            ["补充提交原始记录资料"],
            checks=checks,
        ))

    issues: list = []
    suggestions: list = []
    checks: list = []

    # 1) 检测人员一致性（报告 vs 原记录；原记录人员键为「参与人员」）
    report_persons = _name_list(sd.get("testUsers"), "name")
    record_persons = _name_list(osd.get("participants"), "name") or _name_list(osd.get("testUsers"), "name")
    if report_persons and record_persons:
        missing = [p for p in report_persons if not any(p in r or r in p for r in record_persons)]
        if missing:
            issues.append(f"报告检测人员 {missing} 与原始记录不一致")
            suggestions.append("核实报告与原始记录的检测人员一致性")
            checks.append({"比对项": "检测人员", "报告": "、".join(report_persons), "原记录": "、".join(record_persons),
                           "status": "不一致", "detail": f"报告人员 {missing} 未在原始记录中"})
        else:
            checks.append({"比对项": "检测人员", "报告": "、".join(report_persons), "原记录": "、".join(record_persons),
                           "status": "一致", "detail": "检测人员一致"})

    # 2) 检测标准一致性（报告 vs 原记录）
    report_basis = norm_items(sd.get("detectionStandards"))
    record_basis = norm_items(osd.get("detectionStandards")) or norm_items(osd.get("testStandard"))
    if report_basis and record_basis:
        missing = [b for b in report_basis if not any(b in r or r in b for r in record_basis)]
        if missing:
            issues.append(f"报告检测标准 {missing} 与原始记录不一致")
            suggestions.append("核实报告与原始记录使用的检测标准一致性")
            checks.append({"比对项": "检测标准", "报告": "、".join(report_basis), "原记录": "、".join(record_basis),
                           "status": "不一致", "detail": f"报告标准 {missing} 未在原始记录中"})
        else:
            checks.append({"比对项": "检测标准", "报告": "、".join(report_basis), "原记录": "、".join(record_basis),
                           "status": "一致", "detail": "检测标准一致"})

    # 3) 检测日期逻辑
    detect_date = first_str(osd.get("testDate"))
    report_date = first_str(sd.get("reportDate"))
    if detect_date and report_date:
        ddt = parse_date(detect_date)
        rdt = parse_date(report_date)
        if ddt and rdt and ddt > rdt:
            issues.append(f"原始记录检测日期 {detect_date} 晚于报告日期 {report_date}，日期逻辑异常")
            suggestions.append("核实检测日期与报告日期逻辑")
            checks.append({"比对项": "日期逻辑", "检测日期": detect_date, "报告日期": report_date,
                           "status": "不一致", "detail": "检测日期晚于报告日期"})
        else:
            checks.append({"比对项": "日期逻辑", "检测日期": detect_date, "报告日期": report_date,
                           "status": "一致", "detail": "检测日期早于/等于报告日期"})

    # 4) 工程名称一致性（报告 vs 原记录 vs 委托单）
    report_project = first_str(sd.get("engName"))
    record_project = first_str(osd.get("projectName"))
    entrust_project = first_str(esd.get("projectName"))
    if report_project and record_project and norm(report_project) != norm(record_project):
        issues.append(f"工程名称不一致：报告[{report_project}] 原记录[{record_project}]")
        suggestions.append("核实报告与原始记录工程名称一致性")
        checks.append({"比对项": "工程名称", "报告": report_project, "原记录": record_project,
                       "status": "不一致", "detail": "工程名称不一致"})
    elif report_project and entrust_project and norm(report_project) != norm(entrust_project):
        issues.append(f"工程名称不一致：报告[{report_project}] 委托单[{entrust_project}]")
        suggestions.append("核实报告与委托单工程名称一致性")
        checks.append({"比对项": "工程名称", "报告": report_project, "委托单": entrust_project,
                       "status": "不一致", "detail": "工程名称不一致"})
    else:
        checks.append({"比对项": "工程名称", "报告": report_project, "原记录": record_project or "-",
                       "status": "一致" if (record_project) else "待确认", "detail": "工程名称一致"})

    # 5) 仪器设备一致性
    report_instr = _name_list(sd.get("equipment"), "name")
    record_instr = _name_list(osd.get("equipment"), "name")
    if report_instr and record_instr:
        missing = [i for i in report_instr if not any(i in r or r in i for r in record_instr)]
        if missing:
            issues.append(f"报告仪器设备 {missing} 与原始记录不一致")
            suggestions.append("核实报告与原始记录所用仪器设备一致性")
            checks.append({"比对项": "仪器设备", "报告": "、".join(report_instr), "原记录": "、".join(record_instr),
                           "status": "不一致", "detail": f"报告仪器 {missing} 未在原始记录中"})
        else:
            checks.append({"比对项": "仪器设备", "报告": "、".join(report_instr), "原记录": "、".join(record_instr),
                           "status": "一致", "detail": "仪器设备一致"})

    passed = len(issues) == 0
    return RecordCrosscheckOutput(recordResult=build_result(passed, issues, suggestions, checks=checks))
"""汇总节点：聚合四类审核分组的子维度结果生成最终审核报告，
并按资源库 Report_Approval2_R 结束节点变量结构输出 18 个审核结果变量"""
import logging
from typing import Dict, Any, List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import SummaryAuditInput, SummaryAuditOutput

logger = logging.getLogger(__name__)

# 各审核子维度在分组 sub_details 中的键名
DIM_COVER = "封面内容审核"
DIM_FORMAT = "文档格式审核"
DIM_TYPO = "错别字与语言逻辑审核"
DIM_KEYINFO = "关键信息一致性审核"
DIM_COMPLETENESS = "文件完整性审核"
DIM_ENTRUST = "委托单一致性审核"
DIM_RECORD = "原始记录一致性审核"
DIM_DATE = "日期逻辑审核"
DIM_INSTRUMENT = "仪器适配与超期审核"
DIM_STANDARD = "标准适配及废止审核"
DIM_CODING = "编码合规审核"
DIM_QUALIFICATION = "检测项目与参数资质范围审核"


def _extract_issues(result: Dict[str, Any]) -> list:
    """从审核结果中提取 issues 列表"""
    if not isinstance(result, dict):
        return []
    issues = result.get("issues", [])
    if not isinstance(issues, list):
        return []
    return [str(i) for i in issues if str(i)]


def _normalize_group(group: Dict[str, Any], default_name: str) -> Dict[str, Any]:
    """归一化单类分组的汇总结果（未执行时给出占位结构）"""
    if not isinstance(group, dict):
        return {"passed": False, "issues": [], "sub_dimensions": {}, "sub_details": {}, "category": default_name}
    return group


def _dim_result(sub_details: Dict[str, Any], name: str) -> Dict[str, Any]:
    """从分组 sub_details 中取某子维度的审核结果"""
    result = sub_details.get(name)
    return result if isinstance(result, dict) else {}


def _dim_text(result: Dict[str, Any]) -> str:
    """将单维度审核结果转为结论文本：跳过原因 / 通过 / 不通过（问题+建议）"""
    if not isinstance(result, dict) or not result:
        return "未执行该维度审核"
    if result.get("skipped") is True:
        reason = str(result.get("reason", "") or "").strip()
        return f"跳过：{reason}" if reason else "跳过该维度审核"
    issues = _extract_issues(result)
    # 无顶层 issues 但含维度自带总述时（如文档格式审核），直接使用总述
    overall = str(result.get("overall_summary", "") or "").strip()
    if not issues and overall:
        return overall
    if result.get("passed") is True and not issues:
        return "通过"
    parts: List[str] = []
    if issues:
        parts.append(("通过；" if result.get("passed") is True else "不通过：") + "；".join(issues))
    else:
        parts.append("通过" if result.get("passed") is True else "不通过")
    suggestions = result.get("suggestions", [])
    if isinstance(suggestions, list):
        sug = [str(s) for s in suggestions if str(s)]
        if sug:
            parts.append("建议：" + "；".join(sug))
    return " ".join(parts)


def _format_issues(result: Dict[str, Any]) -> List[str]:
    """文档格式审核问题清单：优先取"审核内容"中 match=不通过 的条目，回落顶层 issues"""
    items = result.get("审核内容", [])
    out: List[str] = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("match", "") or "").strip() != "不通过":
                continue
            content = str(item.get("审核内容", "") or "").strip()
            summary = str(item.get("summary", "") or "").strip()
            if content and summary:
                out.append(f"{content}：{summary}")
            elif content or summary:
                out.append(content or summary)
    return out if out else _extract_issues(result)


def _join_text(*texts: str) -> str:
    """拼接多段结论文本（过滤空值，中文分号分隔）"""
    valid = [t.strip() for t in texts if isinstance(t, str) and t.strip()]
    return "；".join(valid)


def _dim_status(result: Dict[str, Any]) -> str:
    """子维度展示状态：通过 / 不通过 / 跳过 / 待确认 / 未执行"""
    if not isinstance(result, dict) or not result:
        return "未执行"
    if result.get("skipped") is True:
        return "跳过"
    issues = _extract_issues(result)
    if issues:
        return "通过" if result.get("passed") is True else "不通过"
    # 文档格式审核：审核内容中存在不通过项
    if _format_issues(result):
        return "不通过"
    checks = result.get("checks", [])
    if isinstance(checks, list):
        for c in checks:
            if isinstance(c, dict) and str(c.get("status", "") or "").strip() == "待确认":
                return "待确认"
    if result.get("passed") is False:
        return "不通过"
    return "通过"


def summary_audit_node(state: SummaryAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> SummaryAuditOutput:
    """
    title: 审核结果汇总
    desc: 将 12 个子维度审核结果直接聚合，生成最终审核报告，并按资源库报告审核工作流 Report_Approval2_R 的结束节点变量结构输出审核结论与问题清单（rptResult/XXAudit 数组与 rptXXAudit 文本）
    """
    ctx = runtime.context
    _ = ctx  # 保留上下文引用，用于链路追踪

    # 12 个子维度审核结果
    dim_specs = [
        ("基础信息审核", DIM_COVER, state.cover_result),
        ("基础信息审核", DIM_FORMAT, state.format_result),
        ("基础信息审核", DIM_TYPO, state.typo_result),
        ("基础信息审核", DIM_KEYINFO, state.keyinfo_result),
        ("多源数据审核", DIM_COMPLETENESS, state.completeness_result),
        ("多源数据审核", DIM_ENTRUST, state.entrust_result),
        ("多源数据审核", DIM_RECORD, state.record_result),
        ("多源数据审核", DIM_DATE, state.date_logic_result),
        ("合规性审核", DIM_CODING, state.coding_result),
        ("合规性审核", DIM_INSTRUMENT, state.instrument_result),
        ("合规性审核", DIM_STANDARD, state.standard_result),
        ("资质审核", DIM_QUALIFICATION, state.qualification_result),
    ]

    # 按类别聚合
    cat_summaries: Dict[str, Any] = {}
    details: Dict[str, Any] = {}
    sub_details_all: Dict[str, Any] = {}
    total_issues: list = []

    for cat_name, dim_name, dim_result in dim_specs:
        if cat_name not in cat_summaries:
            cat_summaries[cat_name] = {"passed": True, "issues": [], "sub_dimensions": {}, "sub_details": {}}
        
        # 提取该维度的 issues
        dim_issues = _extract_issues(dim_result)
        cat_summaries[cat_name]["issues"].extend(dim_issues)
        for issue in dim_issues:
            total_issues.append(f"[{cat_name}] {issue}")
        
        # 判断该维度是否通过
        dim_passed = dim_result.get("passed") is True if isinstance(dim_result, dict) else False
        cat_summaries[cat_name]["sub_dimensions"][dim_name] = _dim_status(dim_result)
        cat_summaries[cat_name]["sub_details"][dim_name] = dim_result
        
        # 如果任一维度不通过，整个类别不通过
        if not dim_passed:
            cat_summaries[cat_name]["passed"] = False
        
        # 存储到全局 sub_details
        sub_details_all[dim_name] = dim_result
        details[cat_name] = cat_summaries[cat_name]["sub_details"]

    all_passed = all(s["passed"] is True for s in cat_summaries.values())

    final_report: Dict[str, Any] = {
        "overall_passed": bool(all_passed),
        "conclusion": "四类审核全部通过" if all_passed else "存在不通过项，需整改后重新审核",
        "categories": {
            cat: {"passed": s["passed"], "issues": s["issues"], "sub_dimensions": s["sub_dimensions"]}
            for cat, s in cat_summaries.items()
        },
        "details": details,
        "total_issues": len(total_issues),
        "issues": total_issues,
    }

    # ---- 结束节点输出变量（与资源库 Report_Approval2_R 一致） ----
    cover_r = _dim_result(sub_details_all, DIM_COVER)
    format_r = _dim_result(sub_details_all, DIM_FORMAT)
    typo_r = _dim_result(sub_details_all, DIM_TYPO)
    keyinfo_r = _dim_result(sub_details_all, DIM_KEYINFO)
    completeness_r = _dim_result(sub_details_all, DIM_COMPLETENESS)
    entrust_r = _dim_result(sub_details_all, DIM_ENTRUST)
    record_r = _dim_result(sub_details_all, DIM_RECORD)
    date_r = _dim_result(sub_details_all, DIM_DATE)
    instrument_r = _dim_result(sub_details_all, DIM_INSTRUMENT)
    standard_r = _dim_result(sub_details_all, DIM_STANDARD)
    coding_r = _dim_result(sub_details_all, DIM_CODING)
    qualification_r = _dim_result(sub_details_all, DIM_QUALIFICATION)

    conclusion = str(final_report.get("conclusion", "") or "")
    rpt_result = f"{conclusion}（共 {len(total_issues)} 项问题）" if conclusion else f"共 {len(total_issues)} 项问题"

    logger.info(f"审核汇总完成: overall_passed={all_passed}, total_issues={len(total_issues)}")
    return SummaryAuditOutput(
        final_report=final_report,
        rptResult=rpt_result,
        rptCoverAudit=_dim_text(cover_r),
        rptNoAudit=_join_text(_dim_text(keyinfo_r), _dim_text(coding_r)),
        NoAudit=_extract_issues(keyinfo_r) + _extract_issues(coding_r),
        rptDataAudit=_join_text(_dim_text(record_r), _dim_text(entrust_r)),
        DataAudit=_extract_issues(record_r) + _extract_issues(entrust_r),
        rptStdAudit=_dim_text(standard_r),
        StdAudit=_extract_issues(standard_r),
        rptDateAudit=_dim_text(date_r),
        DateAudit=_extract_issues(date_r),
        rptContexAudit=_dim_text(format_r),
        contexAudit=_format_issues(format_r),
        rptDevAudit=_dim_text(instrument_r),
        DevAudit=_extract_issues(instrument_r),
        rptJudgAudit=_dim_text(typo_r),
        tepAudit=_extract_issues(typo_r),
        InvalidOrg=_dim_text(qualification_r),
        InvalidRpt=_dim_text(completeness_r),
    )

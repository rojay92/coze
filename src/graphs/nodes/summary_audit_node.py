"""汇总节点：聚合四类审核分组的子维度结果生成最终审核报告"""
import logging
from typing import Dict, Any
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import SummaryAuditInput, SummaryAuditOutput

logger = logging.getLogger(__name__)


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


def summary_audit_node(state: SummaryAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> SummaryAuditOutput:
    """
    title: 审核结果汇总
    desc: 将基础信息、多源数据、合规性、资质四类审核分组结果聚合，生成最终审核报告
    """
    ctx = runtime.context
    _ = ctx  # 保留上下文引用，用于链路追踪

    # 四类审核分组的汇总结果
    group_specs = [
        ("基础信息审核", state.basic_group_result),
        ("多源数据审核", state.multi_group_result),
        ("合规性审核", state.compliance_group_result),
        ("资质审核", state.qualification_group_result),
    ]

    cat_summaries: Dict[str, Any] = {}
    details: Dict[str, Any] = {"资料上传检查": state.upload_check if isinstance(state.upload_check, dict) else {}}
    total_issues: list = []

    for cat_name, group in group_specs:
        g = _normalize_group(group, cat_name)
        sub_details = g.get("sub_details", {}) if isinstance(g.get("sub_details", {}), dict) else {}
        sub_passed_map = g.get("sub_dimensions", {}) if isinstance(g.get("sub_dimensions", {}), dict) else {}
        cat_issues_raw = _extract_issues(g)

        cat_issues: list = []
        for issue in cat_issues_raw:
            cat_issues.append(str(issue))
            total_issues.append(f"[{cat_name}] {issue}")

        passed = g.get("passed") is True
        # 兼容未执行分组时无 sub_dimensions / 无详情的情况
        cat_summaries[cat_name] = {
            "passed": passed,
            "issues": cat_issues,
            "sub_dimensions": sub_passed_map,
            "sub_details": sub_details,
        }
        details[cat_name] = sub_details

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

    logger.info(f"审核汇总完成: overall_passed={all_passed}, total_issues={len(total_issues)}")
    return SummaryAuditOutput(final_report=final_report)
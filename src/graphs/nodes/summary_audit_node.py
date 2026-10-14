"""汇总节点：聚合各维度审核结果生成最终审核报告"""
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


def summary_audit_node(state: SummaryAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> SummaryAuditOutput:
    """
    title: 审核结果汇总
    desc: 聚合格式、关键信息、委托单比对、原始记录比对、仪器设备、标准规范、编码规则、资质范围等全部维度审核结果，生成最终审核报告
    """
    ctx = runtime.context
    _ = ctx  # 保留上下文引用，用于链路追踪

    dimensions = {
        "资料上传检查": {"result": state.upload_check, "passed": state.upload_check.get("passed", False), "issues": _extract_issues(state.upload_check)},
        "格式规范与完整性": {"result": state.format_result, "passed": state.format_result.get("passed", False), "issues": _extract_issues(state.format_result)},
        "关键信息一致性": {"result": state.keyinfo_result, "passed": state.keyinfo_result.get("passed", False), "issues": _extract_issues(state.keyinfo_result)},
        "委托单交叉比对": {"result": state.commission_result, "passed": state.commission_result.get("passed", False), "issues": _extract_issues(state.commission_result)},
        "原始记录三方比对": {"result": state.record_result, "passed": state.record_result.get("passed", False), "issues": _extract_issues(state.record_result)},
        "仪器设备审核": {"result": state.instrument_result, "passed": state.instrument_result.get("passed", False), "issues": _extract_issues(state.instrument_result)},
        "标准规范审核": {"result": state.standard_result, "passed": state.standard_result.get("passed", False), "issues": _extract_issues(state.standard_result)},
        "编码规则审核": {"result": state.coding_result, "passed": state.coding_result.get("passed", False), "issues": _extract_issues(state.coding_result)},
        "资质范围预审": {"result": state.qualification_result, "passed": state.qualification_result.get("passed", False), "issues": _extract_issues(state.qualification_result)},
    }

    total_issues = []
    for name, item in dimensions.items():
        for issue in item["issues"]:
            total_issues.append(f"[{name}] {issue}")

    all_passed = all(item["passed"] is True for item in dimensions.values())

    final_report: Dict[str, Any] = {
        "overall_passed": bool(all_passed),
        "conclusion": "全部审核维度通过" if all_passed else "存在不通过项，需整改后重新审核",
        "dimensions": {
            name: {"passed": item["passed"], "issues": item["issues"]}
            for name, item in dimensions.items()
        },
        "details": {
            name: item["result"]
            for name, item in dimensions.items()
        },
        "total_issues": len(total_issues),
        "issues": total_issues,
    }

    logger.info(f"审核汇总完成: overall_passed={all_passed}, total_issues={len(total_issues)}")
    return SummaryAuditOutput(final_report=final_report)
"""汇总节点：聚合四类审核维度结果生成最终审核报告"""
import logging
from typing import Dict, Any, List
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
    desc: 将基础信息、多源数据、合规性、资质四类审核的十二个维度结果聚合，生成最终审核报告
    """
    ctx = runtime.context
    _ = ctx  # 保留上下文引用，用于链路追踪

    # 四大类审核，每类含若干子维度
    categories: Dict[str, list] = {
        "基础信息审核": [
            ("封面内容审核", state.cover_result),
            ("文档格式审核", state.format_result),
            ("错别字与语言逻辑审核", state.typo_result),
            ("关键信息一致性审核", state.keyinfo_result),
        ],
        "多源数据审核": [
            ("文件完整性审核", state.completeness_result),
            ("委托单一致性审核", state.entrust_result),
            ("原始记录一致性审核", state.record_result),
            ("日期逻辑审核", state.date_logic_result),
        ],
        "合规性审核": [
            ("仪器适配与超期审核", state.instrument_result),
            ("标准适配及废止审核", state.standard_result),
            ("编码合规审核", state.coding_result),
        ],
        "资质审核": [
            ("检测项目与参数资质范围审核", state.qualification_result),
        ],
    }

    details: Dict[str, Any] = {"资料上传检查": state.upload_check if isinstance(state.upload_check, dict) else {}}
    dimension_passed: Dict[str, bool] = {}
    cat_summaries: Dict[str, Any] = {}
    total_issues: List[str] = []

    for cat_name, subs in categories.items():
        cat_issues: List[str] = []
        sub_details: Dict[str, Any] = {}
        sub_passed_map: Dict[str, bool] = {}
        all_sub_passed = True
        for sub_name, result in subs:
            res = result if isinstance(result, dict) else {}
            passed = res.get("passed", False) is True
            sub_passed_map[sub_name] = passed
            sub_details[sub_name] = res
            sub_issues = _extract_issues(res)
            for issue in sub_issues:
                cat_issues.append(f"[{sub_name}] {issue}")
                total_issues.append(f"[{cat_name}][{sub_name}] {issue}")
            if not passed:
                all_sub_passed = False
            dimension_passed[sub_name] = passed
        cat_summaries[cat_name] = {
            "passed": all_sub_passed,
            "issues": cat_issues,
            "sub_dimensions": sub_passed_map,
            "sub_details": sub_details,
        }
        details[cat_name] = {sub: sub_details[sub] for sub, _ in subs}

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
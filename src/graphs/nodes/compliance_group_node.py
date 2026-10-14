"""合规性审核分组节点：将仪器适配与超期/标准适配及废止/编码合规三子维度结果汇聚为「合规性审核」分组"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import ComplianceGroupInput, ComplianceGroupOutput

logger = logging.getLogger(__name__)


def _extract_issues(result: Any) -> list:
    if not isinstance(result, dict):
        return []
    issues = result.get("issues", [])
    if not isinstance(issues, list):
        return []
    return [str(i) for i in issues if str(i)]


def compliance_group_node(state: ComplianceGroupInput, config: RunnableConfig, runtime: Runtime[Context]) -> ComplianceGroupOutput:
    """
    title: 合规性审核分组
    desc: 汇聚仪器适配与超期、标准适配及废止、编码合规三个子维度审核结果，得到「合规性审核」分类的汇总（含通过状态与问题清单）
    """
    ctx = runtime.context
    _ = ctx
    _ = config

    subs = [
        ("仪器适配与超期审核", state.instrument_result),
        ("标准适配及废止审核", state.standard_result),
        ("编码合规审核", state.coding_result),
    ]

    sub_passed: Dict[str, bool] = {}
    sub_details: Dict[str, Any] = {}
    cat_issues: list = []
    all_passed = True
    for sub_name, result in subs:
        res = result if isinstance(result, dict) else {}
        passed = res.get("passed") is True
        sub_passed[sub_name] = passed
        sub_details[sub_name] = res
        for issue in _extract_issues(res):
            cat_issues.append(f"[{sub_name}] {issue}")
        if not passed:
            all_passed = False

    logger.info(f"合规性审核分组完成: passed={all_passed}, issues={len(cat_issues)}")
    return ComplianceGroupOutput(compliance_group_result={
        "category": "合规性审核",
        "passed": all_passed,
        "issues": cat_issues,
        "sub_dimensions": sub_passed,
        "sub_details": sub_details,
    })
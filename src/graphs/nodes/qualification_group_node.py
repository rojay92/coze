"""资质审核分组节点：将检测项目与参数资质范围审核结果汇聚为「资质审核」分组"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import QualificationGroupInput, QualificationGroupOutput

logger = logging.getLogger(__name__)


def _extract_issues(result: Any) -> list:
    if not isinstance(result, dict):
        return []
    issues = result.get("issues", [])
    if not isinstance(issues, list):
        return []
    return [str(i) for i in issues if str(i)]


def qualification_group_node(state: QualificationGroupInput, config: RunnableConfig, runtime: Runtime[Context]) -> QualificationGroupOutput:
    """
    title: 资质审核分组
    desc: 汇聚检测项目与参数资质范围审核结果，得到「资质审核」分类的汇总（含通过状态与问题清单）
    """
    ctx = runtime.context
    _ = ctx
    _ = config

    subs = [
        ("检测项目与参数资质范围审核", state.qualification_result),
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

    logger.info(f"资质审核分组完成: passed={all_passed}, issues={len(cat_issues)}")
    return QualificationGroupOutput(qualification_group_result={
        "category": "资质审核",
        "passed": all_passed,
        "issues": cat_issues,
        "sub_dimensions": sub_passed,
        "sub_details": sub_details,
    })
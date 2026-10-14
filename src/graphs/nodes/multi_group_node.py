"""多源数据审核分组节点：将文件完整性/委托单一致性/原始记录一致性/日期逻辑四子维度结果汇聚为「多源数据审核」分组"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import MultiGroupInput, MultiGroupOutput

logger = logging.getLogger(__name__)


def _extract_issues(result: Any) -> list:
    if not isinstance(result, dict):
        return []
    issues = result.get("issues", [])
    if not isinstance(issues, list):
        return []
    return [str(i) for i in issues if str(i)]


def multi_group_node(state: MultiGroupInput, config: RunnableConfig, runtime: Runtime[Context]) -> MultiGroupOutput:
    """
    title: 多源数据审核分组
    desc: 汇聚文件完整性、委托单一致性、原始记录一致性、日期逻辑四个子维度审核结果，得到「多源数据审核」分类的汇总（含通过状态与问题清单）
    """
    ctx = runtime.context
    _ = ctx
    _ = config

    subs = [
        ("文件完整性审核", state.completeness_result),
        ("委托单一致性审核", state.entrust_result),
        ("原始记录一致性审核", state.record_result),
        ("日期逻辑审核", state.date_logic_result),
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

    logger.info(f"多源数据审核分组完成: passed={all_passed}, issues={len(cat_issues)}")
    return MultiGroupOutput(multi_group_result={
        "category": "多源数据审核",
        "passed": all_passed,
        "issues": cat_issues,
        "sub_dimensions": sub_passed,
        "sub_details": sub_details,
    })
"""基础信息审核分组节点：将封面/格式/错别字语言逻辑/关键信息一致性四子维度结果汇聚为「基础信息审核」分组"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import BasicGroupInput, BasicGroupOutput

logger = logging.getLogger(__name__)


def _extract_issues(result: Any) -> list:
    if not isinstance(result, dict):
        return []
    issues = result.get("issues", [])
    if not isinstance(issues, list):
        return []
    return [str(i) for i in issues if str(i)]


def basic_group_node(state: BasicGroupInput, config: RunnableConfig, runtime: Runtime[Context]) -> BasicGroupOutput:
    """
    title: 基础信息审核分组
    desc: 汇聚封面内容、文档格式、错别字与语言逻辑、关键信息一致性四个子维度审核结果，得到「基础信息审核」分类的汇总（含通过状态与问题清单）
    """
    ctx = runtime.context
    _ = ctx
    _ = config

    subs = [
        ("封面内容审核", state.cover_result),
        ("文档格式审核", state.format_result),
        ("错别字与语言逻辑审核", state.typo_result),
        ("关键信息一致性审核", state.keyinfo_result),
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

    logger.info(f"基础信息审核分组完成: passed={all_passed}, issues={len(cat_issues)}")
    return BasicGroupOutput(basic_group_result={
        "category": "基础信息审核",
        "passed": all_passed,
        "issues": cat_issues,
        "sub_dimensions": sub_passed,
        "sub_details": sub_details,
    })
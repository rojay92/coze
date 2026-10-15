"""审核节点：编码合规审核（LLM Agent，基于知识库编码规则判断编号合规性）"""
import logging
from typing import Any, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CodingAuditInput, CodingAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._audit_utils import build_result

logger = logging.getLogger(__name__)

NUMBER_KEYS = ("报告编号", "委托编号", "任务编号", "样品编号")


def _format_rpt_no(number_data: dict) -> str:
    """将编号明细格式化为待审核文本：类型: 编号值（重复编号去重）"""
    lines: List[str] = []
    seen: set = set()
    for key in NUMBER_KEYS:
        items = number_data.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            value = ""
            if isinstance(item, dict):
                value = str(item.get("value", "") or "").strip()
            elif isinstance(item, str):
                value = item.strip()
            if value and value not in seen:
                seen.add(value)
                lines.append(f"{key}: {value}")
    return "\n".join(lines)


def coding_audit_node(
    state: CodingAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CodingAuditOutput:
    """
    title: 编码规则审核
    desc: 将知识库检索到的编码规则({{rule}})与编号抽取得到的报告编号/委托编号/任务编号/样品编号({{rptNo}})交给大模型，按"先比总长度、再逐段比对固定字符与可变字符位数"的规则判断编号合规性，重复编号只审一次，未提供的编号不审
    integrations: 大语言模型
    """
    ctx = runtime.context

    rule_text = str(state.coding_rules_text or "").strip()
    number_data = state.number_data if isinstance(state.number_data, dict) else {}
    rpt_no = _format_rpt_no(number_data)

    # 编码规则获取失败 → 跳过审核（输出具体失败原因）
    if not rule_text:
        status = state.coding_rule_status if isinstance(state.coding_rule_status, dict) else {}
        failed_reasons = status.get("failed_reasons")
        if isinstance(failed_reasons, list) and failed_reasons:
            reason = "编码规则获取失败: " + "；".join(str(r) for r in failed_reasons)
        else:
            reason = "编码规则获取失败"
        business_type = str(status.get("business_type", "") or "").strip()
        if business_type:
            reason += f"（领域名称lyName: {business_type}）"
        return CodingAuditOutput(coding_result={
            "passed": True,
            "issues": [],
            "suggestions": [f"在资源库编码规则知识库中录入领域[{business_type or '未指定'}]的编码规则文档（含编号段位/长度/类型/固定值/含义），或将该领域编码规则录入工作区coding_rules知识库"],
            "checks": [],
            "skipped": True,
            "reason": reason,
        })

    # 未解析到任何编号 → 跳过审核
    if not rpt_no:
        return CodingAuditOutput(coding_result={
            "passed": True,
            "issues": [],
            "suggestions": ["报告中未解析到任何编号，请补充报告编号/委托编号/任务编号/样品编号"],
            "checks": [],
            "skipped": True,
            "reason": "报告未解析到任何编号",
        })

    result = call_review_llm(ctx, config, {"rule": rule_text, "rptNo": rpt_no})

    issues: List[str] = []
    suggestions: List[str] = []
    checks: List[dict] = []

    details: Any = []
    if isinstance(result, dict) and not result.get("raw"):
        details = result.get("details")
    else:
        logger.warning(f"编码审核未返回有效JSON: {str(result)[:200]}")
        return CodingAuditOutput(coding_result={
            "passed": False,
            "issues": ["编码规则审核未返回有效结果"],
            "suggestions": ["请重试编码规则审核"],
            "checks": [],
        })

    if isinstance(details, list):
        for item in details:
            if not isinstance(item, dict):
                continue
            code_type = str(item.get("type", "") or "").strip()
            value = str(item.get("value", "") or "").strip()
            match = str(item.get("match", "") or "").strip()
            summary = str(item.get("Summary", "") or item.get("summary", "") or "").strip()
            ok = match == "通过"
            detail_text = summary if summary else ("符合编码规则" if ok else "不符合编码规则")
            checks.append({
                "编号类型": code_type,
                "编号": value,
                "status": "一致" if ok else "不一致",
                "detail": detail_text,
            })
            if not ok:
                issues.append(f"{code_type} {value} 不符合编码规则: {summary}")
                suggestions.append(f"按编码规则修正{code_type}: {summary}")

    passed = len(issues) == 0
    logger.info(f"编码规则审核完成: {'通过' if passed else '不通过'}, 共审核 {len(checks)} 项")
    return CodingAuditOutput(coding_result=build_result(passed, issues, suggestions, checks=checks))

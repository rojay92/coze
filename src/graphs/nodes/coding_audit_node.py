"""审核节点：编码合规审核（LLM Agent，基于知识库编码规则判断编号合规性）"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CodingAuditInput, CodingAuditOutput
from graphs.nodes._llm_helper import call_review_llm

logger = logging.getLogger(__name__)

# 模型可能输出的编号类型近义词 → 标准类型
CANONICAL_TYPES: Tuple[str, ...] = ("报告编号", "委托编号", "任务编号", "样品编号", "原始记录编号")
# 归属原始记录侧的编号类型
ORIGIN_TYPE_KEYWORDS: Tuple[str, ...] = ("原始记录编号", "原始记录号", "记录编号", "记录号", "检测记录编号")
_MATCH_PASS_VALUES: Tuple[str, ...] = ("通过", "符合", "合格", "一致", "是")
_MATCH_FAIL_KEYWORDS: Tuple[str, ...] = ("不通过", "不符合", "不合格", "不一致")


def _format_number_text(
    rpt_no: str, entrust_no: str, task_no: str, sample_no: str, origin_no: str
) -> str:
    """将五类编号格式化为待审核文本：类型: 编号值（空值跳过、重复编号去重）"""
    pairs = (
        ("报告编号", rpt_no),
        ("委托编号", entrust_no),
        ("任务编号", task_no),
        ("样品编号", sample_no),
        ("原始记录编号", origin_no),
    )
    lines: List[str] = []
    seen: set = set()
    for key, value in pairs:
        v = str(value or "").strip()
        if v and v not in seen:
            seen.add(v)
            lines.append(f"{key}: {v}")
    return "\n".join(lines)


def _normalize_type(raw_type: Any) -> str:
    """编号类型归一：近义词 → 标准类型"""
    text = str(raw_type or "").strip()
    if not text:
        return "未标注类型"
    for name in CANONICAL_TYPES:
        if name in text:
            return name
    if "原始" in text or "记录" in text:
        return "原始记录编号"
    return text


def _is_origin_type(code_type: str) -> bool:
    """是否属于原始记录侧编号"""
    text = str(code_type or "").strip()
    if "原始记录" in text:
        return True
    return text in ORIGIN_TYPE_KEYWORDS


def _normalize_match(value: Any) -> str:
    """match 归一：通过 / 不通过（未知值按不通过处理，避免漏报）"""
    text = str(value or "").strip()
    if text in _MATCH_PASS_VALUES:
        return "通过"
    if any(word in text for word in _MATCH_FAIL_KEYWORDS):
        return "不通过"
    if not text:
        return "不通过"
    return "通过"


def _split_details(details: Any) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """按编号类型拆分 details：报告侧编号 / 原始记录编号，仅保留不通过项"""
    report_items: List[Dict[str, str]] = []
    origin_items: List[Dict[str, str]] = []
    if not isinstance(details, list):
        return report_items, origin_items
    for item in details:
        if not isinstance(item, dict):
            continue
        code_type = _normalize_type(item.get("type"))
        value = str(item.get("value", "") or "").strip()
        match = _normalize_match(item.get("match"))
        summary = str(item.get("Summary", "") or item.get("summary", "") or "").strip()
        if match == "通过" or not value:
            continue
        record: Dict[str, str] = {
            "Summary": summary or "不符合编码规则",
            "match": "不通过",
            "type": code_type,
            "value": value,
        }
        if _is_origin_type(code_type):
            origin_items.append(record)
        else:
            report_items.append(record)
    return report_items, origin_items


def _side_payload(items: List[Dict[str, str]], pending: bool = False) -> Dict[str, Any]:
    """组装单侧结果：{details, status}"""
    if pending:
        return {"details": [], "status": "待确认"}
    return {"details": items, "status": "不通过" if items else "通过"}


def _to_json(payload: Dict[str, Any]) -> str:
    """序列化为 JSON 字符串（中文不转义）"""
    return json.dumps(payload, ensure_ascii=False)


def coding_audit_node(
    state: CodingAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CodingAuditOutput:
    """
    title: 编码规则审核
    desc: 将知识库检索到的编码规则({{rule}})与编号抽取得到的报告编号/委托编号/任务编号/样品编号/原始记录编号({{reportNo}})交给大模型，按"先比总长度、再逐段比对固定字符与可变字符位数"的规则判断编号合规性，重复编号只审一次，未提供的编号不审；输出 rptNoAudit（报告侧四类编号）与 NoAudit（原始记录编号）两个 JSON 字符串（details[Summary,match,type,value] + status）
    integrations: 大语言模型
    """
    ctx = runtime.context

    rule_text = str(state.codingRulesText or "").strip()
    rpt_no = _format_number_text(
        state.reportNo, state.entrustNo, state.taskNo, state.sampleNo, state.originNo
    )

    # 编码规则获取失败 → 两侧均输出待确认（原因仅写日志，保持两键契约）
    if not rule_text:
        rule_status: Dict[str, Any] = state.codingRuleStatus if isinstance(state.codingRuleStatus, dict) else {}
        failed_reasons: Any = rule_status.get("failed_reasons")
        if isinstance(failed_reasons, list) and failed_reasons:
            reason: str = "编码规则获取失败: " + "；".join(str(r) for r in failed_reasons)
        else:
            reason = "编码规则获取失败"
        business_type: str = str(rule_status.get("business_type", "") or "").strip()
        if business_type:
            reason += f"（领域名称lyName: {business_type}）"
        logger.warning(f"编码规则审核跳过: {reason}")
        pending: Dict[str, Any] = _side_payload([], pending=True)
        return CodingAuditOutput(
            rptNoAudit=_to_json(pending),
            NoAudit=_to_json(pending),
        )

    # 未解析到任何编号 → 无编号可审，两侧均通过（不阻断）
    if not rpt_no:
        logger.warning("编码规则审核跳过: 报告与原始记录中均未解析到编号")
        empty: Dict[str, Any] = _side_payload([])
        return CodingAuditOutput(
            rptNoAudit=_to_json(empty),
            NoAudit=_to_json(empty),
        )

    result: Dict[str, Any] = call_review_llm(ctx, config, {"rule": rule_text, "reportNo": rpt_no})

    # 模型输出非法 JSON → 两侧待确认
    if not isinstance(result, dict) or result.get("raw"):
        logger.warning(f"编码规则审核未返回有效JSON: {str(result)[:200]}")
        pending_payload: Dict[str, Any] = _side_payload([], pending=True)
        return CodingAuditOutput(
            rptNoAudit=_to_json(pending_payload),
            NoAudit=_to_json(pending_payload),
        )

    report_items, origin_items = _split_details(result.get("details"))
    report_payload: Dict[str, Any] = _side_payload(report_items)
    origin_payload: Dict[str, Any] = _side_payload(origin_items)

    logger.info(
        f"编码规则审核完成: 报告侧 {len(report_items)} 项不通过（{report_payload['status']}），"
        f"原始记录侧 {len(origin_items)} 项不通过（{origin_payload['status']}）"
    )
    return CodingAuditOutput(
        rptNoAudit=_to_json(report_payload),
        NoAudit=_to_json(origin_payload),
    )

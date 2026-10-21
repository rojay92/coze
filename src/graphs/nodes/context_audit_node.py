"""审核节点：上下文一致性审核（大模型实现，核查报告抽取的关键数据在全文重复出现时是否一致）"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ContextAuditInput, ContextAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._audit_utils import build_result

logger = logging.getLogger(__name__)

# 问题类型枚举（与提示词约定一致）
TYPE_ENUM: Tuple[str, ...] = (
    "字段不一致",
    "编号不一致",
    "名称不一致",
    "数值不一致",
    "日期不一致",
    "待确认",
    "其他",
)

_MATCH_FAIL_VALUES: Tuple[str, ...] = ("不通过", "未通过", "不符合", "不合格", "不一致", "否")
_MATCH_PASS_VALUES: Tuple[str, ...] = ("通过", "符合", "合格", "一致", "是")
_MATCH_PENDING_VALUES: Tuple[str, ...] = ("待确认", "无法判定", "无法确认")


def _normalize_match(value: Any) -> str:
    """match 归一：不通过 / 通过 / 待确认"""
    text = str(value or "").strip()
    if not text:
        return "待确认"
    if text in _MATCH_FAIL_VALUES:
        return "不通过"
    if text in _MATCH_PENDING_VALUES:
        return "待确认"
    if text in _MATCH_PASS_VALUES:
        return "通过"
    if any(word in text for word in ("不通过", "未通过", "不符合", "不合格", "不一致")):
        return "不通过"
    if any(word in text for word in ("待确认", "无法")):
        return "待确认"
    if any(word in text for word in ("通过", "符合", "合格", "一致")):
        return "通过"
    return "待确认"


def _infer_type(field: str, summary: str) -> str:
    """模型未给出合法 type 时，按关键词推导问题类型"""
    text = f"{field}{summary}"
    if "编号" in text:
        return "编号不一致"
    if "日期" in text or "时间" in text:
        return "日期不一致"
    if any(word in text for word in ("单位", "名称", "人名", "姓名", "公司")):
        return "名称不一致"
    if any(word in text for word in ("等级", "数值", "强度", "抗渗", "尺寸", "数量", "规格")):
        return "数值不一致"
    return "字段不一致"


def _parse_items(result: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """解析模型输出为 non_compliant_items 明细 + 扁平化问题清单。
    优先读取 non_compliant_items（与系统提示词输出格式一致），兼容旧版 issues。"""
    items: List[Dict[str, Any]] = []
    flat: List[str] = []
    raw_items = result.get("non_compliant_items", result.get("issues", []))
    if not isinstance(raw_items, list):
        return items, flat

    for idx, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            continue
        match = _normalize_match(raw.get("match"))
        if match == "通过":
            continue
        field = str(raw.get("field", "") or "").strip()
        if not field:
            field = "未命名字段"
        summary = str(raw.get("summary", "") or "").strip()
        if not summary:
            summary = f"{field}在报告全文各处取值不一致"
        type_name = str(raw.get("type", "") or "").strip()
        if type_name not in TYPE_ENUM:
            type_name = _infer_type(field, summary)
        items.append({
            "aNo": idx,
            "field": field,
            "match": match,
            "type": type_name,
            "summary": summary,
        })
        flat.append(f"{field}：{summary}")
    return items, flat


def context_audit_node(
    state: ContextAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ContextAuditOutput:
    """
    title: 报告上下文一致性审核
    desc: 核查报告中抽取的关键数据（编号/单位/名称/日期/数值等）在全文重复出现时取值是否保持一致
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_text = state.reportText if isinstance(state.reportText, str) else ""
    report_data = state.reportData if isinstance(state.reportData, dict) else {}

    # 报告全文为空：无法审核，收敛为待确认
    if not report_text.strip():
        payload = {"status": "待确认"}
        logger.info("上下文一致性审核跳过: 报告全文为空")
        return ContextAuditOutput(rptContextAudit=json.dumps(payload, ensure_ascii=False))

    # 无抽取到的关键数据：无可审核对象，不阻断
    if not report_data:
        payload = {"status": "通过"}
        logger.info("上下文一致性审核跳过: 未抽取到关键数据")
        return ContextAuditOutput(rptContextAudit=json.dumps(payload, ensure_ascii=False))

    try:
        result = call_review_llm(
            ctx,
            config,
            {"reportText": report_text, "reportData": report_data},
        )
    except Exception as exc:
        logger.exception("上下文一致性审核调用大模型失败")
        payload = {"status": "待确认"}
        return ContextAuditOutput(rptContextAudit=json.dumps(payload, ensure_ascii=False))

    items, flat_issues = _parse_items(result)

    fail_count = sum(1 for item in items if item.get("match") == "不通过")
    pending_count = sum(1 for item in items if item.get("match") == "待确认")

    if fail_count > 0:
        status = "不通过"
    elif pending_count > 0:
        status = "待确认"
    else:
        status = "通过"

    payload: Dict[str, Any] = {"status": status}
    if items:
        payload["non_compliant_items"] = items
    logger.info(
        "上下文一致性审核完成: status=%s, 不一致项=%d, 待确认项=%d",
        status,
        fail_count,
        pending_count,
    )
    return ContextAuditOutput(rptContextAudit=json.dumps(payload, ensure_ascii=False))

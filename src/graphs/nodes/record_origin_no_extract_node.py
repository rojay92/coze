"""编号抽取节点：从原始记录全文中抽取原始记录编号，含原文定位"""
import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import RecordOriginNoExtractInput, RecordOriginNoExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)

ORIGIN_NO_KEY = "originNo"


def _normalize_origin_numbers(result: Any) -> dict:
    """规范化原始记录编号抽取结果：[{value, context}] 数组（去重保序）"""
    if not isinstance(result, dict) or result.get("raw"):
        logger.warning("原始记录编号抽取未返回有效JSON")
        return {ORIGIN_NO_KEY: []}

    raw = result.get(ORIGIN_NO_KEY)
    items: list = []
    seen: set = set()
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                value = str(item.get("value", "") or "").strip()
                context = str(item.get("context", "") or "").strip()
                if value and value not in seen:
                    seen.add(value)
                    items.append({"value": value, "context": context})
            elif isinstance(item, str) and item.strip():
                value = item.strip()
                if value not in seen:
                    seen.add(value)
                    items.append({"value": value, "context": ""})
    elif isinstance(raw, str) and raw.strip():
        items.append({"value": raw.strip(), "context": ""})
    return {ORIGIN_NO_KEY: items}


def _first_origin_no(number_data: dict) -> str:
    """取首个非空的原始记录编号"""
    if not isinstance(number_data, dict):
        return ""
    items = number_data.get(ORIGIN_NO_KEY)
    if not isinstance(items, list):
        return ""
    for item in items:
        if isinstance(item, dict):
            value = str(item.get("value", "") or "").strip()
            if value:
                return value
        elif isinstance(item, str) and item.strip():
            return item.strip()
    return ""


def record_origin_no_extract_node(
    state: RecordOriginNoExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RecordOriginNoExtractOutput:
    """
    title: 原始记录编号抽取
    desc: 从原始记录全文中抽取原始记录编号，输出 originNo（取首个非空值），找不到返回空字符串，禁止编造；与报告侧的编号抽取节点对称实现
    integrations: 大语言模型
    """
    ctx = runtime.context

    origin_text = resolve_document_text(
        ctx,
        text="\n\n".join(state.originTexts),
        library_ids=state.originLibrary,
        title="原始记录",
    )
    if not origin_text or not origin_text.strip():
        logger.warning("原始记录文本为空，原始记录编号抽取返回空结果")
        return RecordOriginNoExtractOutput(originNo="")

    result = call_review_llm(ctx, config, {"originTexts": origin_text})
    number_data = _normalize_origin_numbers(result)

    origin_no = _first_origin_no(number_data)
    candidates = number_data.get(ORIGIN_NO_KEY) or []
    logger.info(
        f"原始记录编号抽取完成，共抽取 {len(candidates)} 个候选编号，"
        f"原始记录编号(originNo)={origin_no or '未抽取到'}"
    )
    return RecordOriginNoExtractOutput(originNo=origin_no)

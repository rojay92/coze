"""编号抽取节点：从报告全文中抽取报告编号/委托编号/任务编号/样品编号，含原文定位"""
import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import NumberExtractInput, NumberExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)

NUMBER_KEYS = ("报告编号", "委托编号", "任务编号", "样品编号")


def _normalize_number_data(result: Any) -> dict:
    """规范化编号抽取结果：4 类编号各为 [{value, context}] 数组"""
    data: dict = {}
    if not isinstance(result, dict) or result.get("raw"):
        logger.warning("编号抽取未返回有效JSON")
        return {key: [] for key in NUMBER_KEYS}

    for key in NUMBER_KEYS:
        raw = result.get(key)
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
        data[key] = items
    return data


def number_extract_node(
    state: NumberExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> NumberExtractOutput:
    """
    title: 报告编号抽取
    desc: 从报告全文中抽取报告编号、委托编号、任务编号、样品编号四类编号及其原文片段定位，找不到返回空数组，禁止编造
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_text = resolve_document_text(
        ctx,
        text=state.report_text,
        library_ids=state.report_library,
        title="报告",
    )
    if not report_text or not report_text.strip():
        logger.warning("报告文本为空，编号抽取返回空结果")
        return NumberExtractOutput(number_data={key: [] for key in NUMBER_KEYS})

    result = call_review_llm(ctx, config, {"report_text": report_text})
    number_data = _normalize_number_data(result)

    total = sum(len(number_data.get(key, [])) for key in NUMBER_KEYS)
    logger.info(f"编号抽取完成，共抽取 {total} 个编号")
    return NumberExtractOutput(number_data=number_data)

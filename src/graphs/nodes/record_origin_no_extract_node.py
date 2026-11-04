"""编号抽取节点：从原始记录全文中抽取五类编号（原始记录编号/报告编号/委托编号/任务编号/样品编号），含原文定位"""
import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import RecordOriginNoExtractInput, RecordOriginNoExtractOutput
from graphs.nodes._llm_helper import call_review_llm, safe_call_review_llm
from graphs.nodes._doc_text_cache import read_doc_texts
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._audit_utils import clip_for_llm, origin_text_available  # noqa: F401 - clip_for_llm 兼容历史引用
from graphs.nodes._anchor_helper import field_level_excerpt

logger = logging.getLogger(__name__)

NUMBER_KEYS = ("originNo", "reportNo", "entrustNo", "taskNo", "sampleNo")


def _first_number_value(number_data: dict, key: str = "originNo") -> str:
    """从编号抽取结果中取指定类型的首个非空编号值"""
    if not isinstance(number_data, dict):
        return ""
    items = number_data.get(key)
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


def _normalize_number_data(result: Any) -> dict:
    """规范化编号抽取结果：5 类编号各为 [{value, context}] 数组"""
    data: dict = {}
    if not isinstance(result, dict) or result.get("raw"):
        logger.warning("原始记录编号抽取未返回有效JSON")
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


def record_origin_no_extract_node(
    state: RecordOriginNoExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RecordOriginNoExtractOutput:
    """
    title: 原始记录编号抽取
    desc: 从原始记录全文中抽取原始记录编号、报告编号、委托编号、任务编号、样品编号五类编号，输出 originNoData（五类编号对象）与平铺 originNo（取首个非空原始记录编号），找不到返回空字符串，禁止编造；与报告侧的编号抽取节点对称实现
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 没有原始记录 / 原始记录全部无效：不抽取原始记录侧编号
    if not origin_text_available(state.originTexts):
        logger.info("未提供有效原始记录，跳过原始记录编号抽取")
        return RecordOriginNoExtractOutput(
            originNo="",
            originNoData={},
        )

    origin_text = resolve_document_text(
        ctx,
        text="\n\n".join(read_doc_texts(state.originTexts)),
        library_ids=state.originLibrary,
        title="原始记录",
    )
    if not origin_text or not origin_text.strip():
        logger.warning("原始记录文本为空，原始记录编号抽取返回空结果")
        return RecordOriginNoExtractOutput(
            originNo="",
            originNoData={key: "" for key in NUMBER_KEYS},
        )

    # 输入瘦身：编号通常出现在页眉/页脚/表头，用「开头 + 编号锚点 + 结尾」片段替代整篇
    excerpt_text: str = field_level_excerpt(
        origin_text,
        head_chars=4000,
        tail_chars=1000,
        anchor_chars=4000,
    )
    logger.info(
        "原始记录编号抽取输入瘦身：原文 %d 字符 → 片段 %d 字符（压缩 %.1f%%）",
        len(origin_text),
        len(excerpt_text),
        (1 - len(excerpt_text) / max(1, len(origin_text))) * 100,
    )

    result, llm_error = safe_call_review_llm(
        ctx, config,
        {"originTexts": excerpt_text},
    )
    if llm_error:
        logger.error("原始记录编号抽取调用大模型失败: %s", llm_error)
    number_data = _normalize_number_data(result)


    origin_no = _first_number_value(number_data, "originNo")
    origin_no_data = {
        "originNo": origin_no,
        "reportNo": _first_number_value(number_data, "reportNo"),
        "entrustNo": _first_number_value(number_data, "entrustNo"),
        "taskNo": _first_number_value(number_data, "taskNo"),
        "sampleNo": _first_number_value(number_data, "sampleNo"),
    }
    total = sum(len(number_data.get(key, [])) for key in NUMBER_KEYS)
    logger.info(
        f"原始记录编号抽取完成，共抽取 {total} 个编号，"
        f"原始记录编号(originNo)={origin_no or '未抽取到'}，"
        f"报告编号={origin_no_data['reportNo'] or '空'}，"
        f"委托编号={origin_no_data['entrustNo'] or '空'}，"
        f"任务编号={origin_no_data['taskNo'] or '空'}，"
        f"样品编号={origin_no_data['sampleNo'] or '空'}"
    )
    return RecordOriginNoExtractOutput(
        originNo=origin_no,
        originNoData=origin_no_data,
    )

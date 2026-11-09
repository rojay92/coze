"""原始记录编号抽取节点：按文件逐份抽取五类编号（原始记录编号/报告编号/委托编号/任务编号/样品编号），结果不合并"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import (
    OriginNoDataItem,
    OriginRecordText,
    RecordOriginNoExtractInput,
    RecordOriginNoExtractOutput,
)
from graphs.nodes._llm_helper import safe_call_review_llm
from graphs.nodes._doc_text_cache import read_doc_text
from graphs.nodes._knowledge_helper import resolve_document_text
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


def _empty_file_data_no() -> Dict[str, str]:
    """单份文件未抽到任何编号时的空结构"""
    return {key: "" for key in NUMBER_KEYS}


def record_origin_no_extract_node(
    state: RecordOriginNoExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RecordOriginNoExtractOutput:
    """
    title: 原始记录编号抽取
    desc: 对 originTexts 中的每一份原始记录文件分别单独抽取五类编号（原始记录编号、报告编号、委托编号、任务编号、样品编号），一份文件一次大模型调用、结果绝不跨文件合并，按文件分组输出 originNoData：每项含 fileIndex（文件序号）、fileName（文件名称，由代码写入）、fileDataNo（该文件的五类编号，每类为 value/context 列表）；单份无文本时用同一 fileIndex 的知识库文档兜底，仍无内容则输出空结构；禁止编造编号
    integrations: 大语言模型
    """
    ctx = runtime.context

    records: List[OriginRecordText] = [item for item in (state.originTexts or []) if item.hasText]
    if not records:
        logger.info("未提供有效原始记录，跳过原始记录编号抽取")
        return RecordOriginNoExtractOutput(originNoData=[])

    library_map: Dict[int, str] = {
        doc.fileIndex: doc.libraryId for doc in (state.originLibrary or []) if doc.libraryId
    }

    items: List[OriginNoDataItem] = []
    for record in records:
        record_text: str = read_doc_text(record.fileText)
        library_id: str = library_map.get(record.fileIndex, "")
        resolved_text: str = resolve_document_text(
            ctx,
            text=record_text,
            library_ids=[library_id] if library_id else [],
            title=f"原始记录第{record.fileIndex}份",
        )
        if not resolved_text or not resolved_text.strip():
            logger.warning(
                f"第 {record.fileIndex} 份原始记录无可用文本，编号抽取返回空结构（{record.fileName}）"
            )
            items.append(
                OriginNoDataItem(
                    fileIndex=record.fileIndex,
                    fileName=record.fileName,
                    fileDataNo=_empty_file_data_no(),
                )
            )
            continue

        # 输入瘦身：编号通常出现在页眉/页脚/表头，用「开头 + 编号锚点 + 结尾」片段替代整篇
        excerpt_text: str = field_level_excerpt(
            resolved_text,
            head_chars=4000,
            tail_chars=1000,
            anchor_chars=4000,
        )
        logger.info(
            "第 %d 份原始记录编号抽取输入瘦身：原文 %d 字符 → 片段 %d 字符",
            record.fileIndex,
            len(resolved_text),
            len(excerpt_text),
        )

        result, llm_error = safe_call_review_llm(
            ctx,
            config,
            {
                "fileName": record.fileName,
                "fileText": excerpt_text,
            },
        )
        if llm_error:
            logger.error("第 %d 份原始记录编号抽取调用大模型失败: %s", record.fileIndex, llm_error)

        number_data: dict = _normalize_number_data(result)
        file_data_no: Dict[str, str] = {
            "originNo": _first_number_value(number_data, "originNo"),
            "reportNo": _first_number_value(number_data, "reportNo"),
            "entrustNo": _first_number_value(number_data, "entrustNo"),
            "taskNo": _first_number_value(number_data, "taskNo"),
            "sampleNo": _first_number_value(number_data, "sampleNo"),
        }
        total: int = sum(len(number_data.get(key, [])) for key in NUMBER_KEYS)
        logger.info(
            "第 %d 份（%s）原始记录编号抽取完成：命中 %d 个编号，originNo=%s，reportNo=%s，entrustNo=%s，taskNo=%s，sampleNo=%s",
            record.fileIndex,
            record.fileName,
            total,
            file_data_no["originNo"] or "空",
            file_data_no["reportNo"] or "空",
            file_data_no["entrustNo"] or "空",
            file_data_no["taskNo"] or "空",
            file_data_no["sampleNo"] or "空",
        )
        items.append(
            OriginNoDataItem(
                fileIndex=record.fileIndex,
                fileName=record.fileName,
                fileDataNo=file_data_no,
            )
        )

    logger.info(
        "原始记录编号抽取完成：共 %d 份，文件清单 %s",
        len(items),
        [item.fileName for item in items],
    )
    return RecordOriginNoExtractOutput(originNoData=items)

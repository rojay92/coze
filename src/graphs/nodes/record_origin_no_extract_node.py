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
from graphs.nodes._evidence_guard_helper import find_field_row_state
from graphs.nodes._field_state import (
    STATE_ABSENT,
    STATE_BLANK,
    STATE_PLACEHOLDER,
    STATE_VALUE,
    is_placeholder_value,
)

logger = logging.getLogger(__name__)

NUMBER_KEYS = ("originNo", "reportNo", "entrustNo", "taskNo", "sampleNo")

# 字段名 → 文本中可能出现的标签（用于「存在性三态」定位，按序尝试）
NUMBER_LABELS: Dict[str, tuple] = {
    "originNo": ("原始记录编号", "记录编号"),
    "reportNo": ("报告编号",),
    "entrustNo": ("委托编号", "委托单编号", "委托单号"),
    "taskNo": ("任务编号", "任务单号", "任务单编号"),
    "sampleNo": ("样品编号",),
}


def _number_states(
    text: str,
    file_data_no: Dict[str, str],
    declared: Any = None,
) -> Dict[str, str]:
    """按文本定位判定各编号字段的存在性状态（absent/blank/placeholder/value）

    - 文本中定位到该编号标签且其后为空 → ``blank``（存在但空白未填写，需判不通过）
    - 文本中定位到该编号标签且其值为占位符（/ \\ — 无）→ ``placeholder``（不判定）
    - 文本中定位到该编号标签且行内有值（模型漏抽）→ ``value``（栏位并非空白）
    - 文本中没有该标签但模型抽到了值 → ``value``（按编码规则判定）
    - 文本中没有该标签且没有取值 → ``absent``（不判定）

    ``declared`` 为模型给出的存在性声明（``{编号类型: bool}``）：模型声明该标签
    **不存在**时以模型为准（表格类文档行定位可能失效）；声明**存在**但无取值时
    判 ``blank``。声明的权重低于「已抽到取值」，避免模型误判把真实编号遮蔽。
    """
    states: Dict[str, str] = {}
    declared_map: Dict[str, Any] = declared if isinstance(declared, dict) else {}
    for key in NUMBER_KEYS:
        value: str = str(file_data_no.get(key, "") or "").strip()
        if value:
            states[key] = STATE_PLACEHOLDER if is_placeholder_value(value) else STATE_VALUE
            continue
        declared_flag: Any = declared_map.get(key)
        if declared_flag is False:
            # 模型明确声明「文档中没有该字段」→ 不判定
            states[key] = STATE_ABSENT
            continue
        if declared_flag is True:
            # 模型明确声明「字段存在」但未抽到取值 → 存在但空白
            states[key] = STATE_BLANK
            continue
        found: bool = False
        row_value: str = ""
        for label in NUMBER_LABELS.get(key, ()):
            found, row_value = find_field_row_state(text, label, [])
            if found:
                break
        if found:
            if not row_value:
                states[key] = STATE_BLANK
            elif is_placeholder_value(row_value):
                states[key] = STATE_PLACEHOLDER
            else:
                # 行内有实际取值（模型漏抽）：栏位并非空白，按有值处理，不得误判 blank
                states[key] = STATE_VALUE
            continue
        states[key] = STATE_ABSENT
    return states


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
    desc: 对 originTexts 中的每一份原始记录文件分别单独抽取五类编号（原始记录编号、报告编号、委托编号、任务编号、样品编号），一份文件一次大模型调用、结果绝不跨文件合并，按文件分组输出 originNoData：每项含 fileIndex（文件序号）、fileName（文件名称，由代码写入）、fileDataNo（该文件的五类编号，每类为 value/context 列表）、fileDataState（各编号字段的存在性三态：absent=文档中无该字段标签、blank=有标签但空白未填写、placeholder=取值为 / \\ — 无 等占位符、value=有实际取值，供编号合规性审核区分「未填写」与「不适用」）；单份无文本时用同一 fileIndex 的知识库文档兜底，仍无内容则输出空结构；禁止编造编号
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
                    fileDataState={key: STATE_ABSENT for key in NUMBER_KEYS},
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
        declared_present: Any = result.get("present") if isinstance(result, dict) else None
        file_data_state: Dict[str, str] = _number_states(resolved_text, file_data_no, declared_present)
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
                fileDataState=file_data_state,
            )
        )

    logger.info(
        "原始记录编号抽取完成：共 %d 份，文件清单 %s",
        len(items),
        [item.fileName for item in items],
    )
    return RecordOriginNoExtractOutput(originNoData=items)

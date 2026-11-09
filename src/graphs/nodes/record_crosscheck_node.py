"""审核节点：温湿度逻辑审核（原始记录环境条件温湿度符合性判定，逐份审核）"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.nodes._doc_text_cache import read_doc_text
from graphs.state import (
    OriginRecordText,
    RecordCrosscheckInput,
    RecordCrosscheckOutput,
    TepAuditItem,
)
from tools.env_condition_extract import extract_env_items

logger = logging.getLogger(__name__)

# 输出变量 originTepAudit 的固定标签（每条结果的输出变量属性）
_OUTPUT_LABEL: str = "温湿度逻辑性审核"


def record_crosscheck_node(
    state: RecordCrosscheckInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RecordCrosscheckOutput:
    """
    title: 温湿度逻辑审核
    desc: 只审核温湿度是否符合要求：对 originTexts 中的每一份原始记录文件分别单独审核（一份文件一条结果，不跨文件合并），抽取该份的实际温度/湿度记录，并与该记录检测依据条款中的温湿度要求原文比对，判断实际值是否落在标准允许区间内；实际值或标准要求取不到时不进行判断（结论为需确认），同一份内多时段记录取最差；结果按文件分组输出到 originTepAudit（每条含 fileIndex/fileName）
    integrations: 大语言模型
    """
    ctx = runtime.context

    records: List[OriginRecordText] = [item for item in (state.originTexts or []) if item.hasText]
    if not records:
        logger.info("温湿度逻辑审核：未提供有效原始记录，本次不进行判断")
        return RecordCrosscheckOutput(originTepAudit=[])

    texts: List[str] = [read_doc_text(record.fileText) for record in records]
    file_names: List[str] = [record.fileName for record in records]

    raw_items: List[Dict[str, Any]] = extract_env_items(ctx, config, texts, file_names)
    name_map: Dict[str, OriginRecordText] = {record.fileName: record for record in records}
    items: List[TepAuditItem] = []
    for position, raw in enumerate(raw_items):
        try:
            item_data: Dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
            item_data["label"] = _OUTPUT_LABEL
            legacy_name: str = str(item_data.pop("file_name", "") or "").strip()
            # 优先按文件名回匹配原文分组记录，匹配不到按位置兜底
            record: OriginRecordText = name_map.get(legacy_name) or (
                records[position] if position < len(records) else records[-1]
            )
            item_data["fileIndex"] = record.fileIndex
            item_data["fileName"] = record.fileName or legacy_name
            items.append(TepAuditItem(**item_data))
        except Exception as exc:  # 单条异常不影响整体审核
            logger.warning("温湿度审核条目构造失败: %s", exc)
            continue
    logger.info(
        "温湿度逻辑审核完成：共 %d 份文件，条目=%s，结论=%s",
        len(records),
        len(items),
        [item.status for item in items],
    )
    return RecordCrosscheckOutput(originTepAudit=items)

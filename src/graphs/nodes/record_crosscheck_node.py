"""审核节点：温湿度逻辑审核（原始记录环境条件温湿度符合性判定，逐份审核）"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.nodes._doc_text_cache import read_doc_text
from graphs.nodes._file_item import build_grouped_result
from graphs.state import (
    OriginRecordText,
    RecordCrosscheckInput,
    RecordCrosscheckOutput,
)
from graphs.nodes._env_audit import build_tep_details
from tools.env_condition_extract import STATUS_FAIL, STATUS_PASS, extract_env_items

logger = logging.getLogger(__name__)

# 输出变量 originTepAudit 的固定标签
_OUTPUT_LABEL: str = "温湿度逻辑性审核"


def record_crosscheck_node(
    state: RecordCrosscheckInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RecordCrosscheckOutput:
    """
    title: 温湿度逻辑审核
    desc: 只审核温湿度是否符合要求：对 originTexts 中的每一份原始记录文件分别单独审核（一份文件一个 fileItem，不跨文件合并），抽取该份的实际温度/湿度记录，并与该记录检测依据条款中的温湿度要求原文比对，判断实际值是否落在标准允许区间内；同一份内多时段记录取最差；实测值或标准要求取不到时按通过处理（summary 说明原因）；结果按文件分组输出到 originTepAudit（JSON 字符串：label + status（各份最差，仅 通过/不通过）+ fileItem[fileIndex,fileName,itemStatus,details[index,tempActual,tempRequired,subStatus,summary]]，温度与湿度各一条 detail，tempActual/tempRequired 只放带单位的数值，subStatus 仅 通过/不通过）
    integrations: 大语言模型
    """
    ctx = runtime.context

    records: List[OriginRecordText] = [item for item in (state.originTexts or []) if item.hasText]
    if not records:
        logger.info("温湿度逻辑审核：未提供有效原始记录，本次不进行判断")
        return RecordCrosscheckOutput(
            originTepAudit=build_grouped_result(
                _OUTPUT_LABEL, [], reason="未提供有效原始记录，本次不进行判断"
            )
        )

    texts: List[str] = [read_doc_text(record.fileText) for record in records]
    file_names: List[str] = [record.fileName for record in records]

    raw_items: List[Dict[str, Any]] = extract_env_items(ctx, config, texts, file_names)
    name_map: Dict[str, OriginRecordText] = {record.fileName: record for record in records}
    file_items: List[Dict[str, Any]] = []
    for position, raw in enumerate(raw_items):
        try:
            finalized: Dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
            legacy_name: str = str(finalized.get("file_name", "") or "").strip()
            # 优先按文件名回匹配原文分组记录，匹配不到按位置兜底
            record: OriginRecordText = name_map.get(legacy_name) or (
                records[position] if position < len(records) else records[-1]
            )
            details: List[Dict[str, Any]] = build_tep_details(finalized)
            # 文件项结论：任一条 detail 不通过即该份不通过，否则通过；取不到数据时按业务口径静默跳过、按通过处理（温湿度维度不产生待确认）
            item_status: str = (
                STATUS_FAIL
                if any(str(detail.get("subStatus", "") or "").strip() == STATUS_FAIL for detail in details)
                else STATUS_PASS
            )
            file_items.append(
                {
                    "fileIndex": record.fileIndex,
                    "fileName": record.fileName or legacy_name,
                    "itemStatus": item_status,
                    "details": details,
                }
            )
        except Exception as exc:  # 单份异常不影响整体审核
            logger.warning("温湿度审核条目构造失败: %s", exc)
            continue

    payload: str = build_grouped_result(
        _OUTPUT_LABEL, file_items, reason="未获取到温湿度审核结果，本次不进行判断"
    )
    logger.info(
        "温湿度逻辑审核完成：共 %d 份文件，条目=%s",
        len(records),
        [item.get("itemStatus") for item in file_items],
    )
    return RecordCrosscheckOutput(originTepAudit=payload)

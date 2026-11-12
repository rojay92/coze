"""有效性过滤节点：按报告 / 原始记录有效性标记清空不参与审核的输入，并剔除无效原始记录文件"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ValidityFilterInput, ValidityFilterOutput
from graphs.nodes._audit_utils import parse_json_payload, read_invalid_origin_indices

logger = logging.getLogger(__name__)


def _drop_invalid_files(items: Any, invalid_indexes: List[int]) -> List[Any]:
    """按 fileIndex 剔除无效原始记录文件，其余保持原有顺序"""
    if not isinstance(items, list):
        return []
    if not invalid_indexes:
        return list(items)
    kept: List[Any] = []
    for item in items:
        file_index: Any = getattr(item, "fileIndex", None)
        if isinstance(file_index, int) and file_index in invalid_indexes:
            continue
        kept.append(item)
    return kept


def validity_filter_node(
    state: ValidityFilterInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ValidityFilterOutput:
    """
    title: 有效性过滤
    desc: 依据报告有效性（InvalidRpt）与原始记录有效性（InvalidOrigin）标记，在审核分组启动前把"不在本次审核范围"的输入置空：报告无效时清空报告侧文本、结构化数据、封面数据、编号数据与各类编号；原始记录整体无效时清空原始记录侧文本与抽取结果；原始记录部分文件无效时按 fileIndex 从各文件列表中剔除，保留的文件照常参与审核。清空后的输入会让下游审核节点走各自的"无数据"分支，不再产出结论
    """
    rpt_flag: Dict[str, Any] = parse_json_payload(state.InvalidRpt)
    origin_flag: Dict[str, Any] = parse_json_payload(state.InvalidOrigin)
    rpt_invalid: bool = str(rpt_flag.get("status", "") or "").strip() == "0"
    origin_all_invalid: bool = str(origin_flag.get("status", "") or "").strip() == "0"
    invalid_indexes: List[int] = read_invalid_origin_indices(state.InvalidOrigin)

    report_text: str = "" if rpt_invalid else (state.reportText if isinstance(state.reportText, str) else "")
    report_data: Dict[str, Any] = {} if rpt_invalid else (dict(state.reportData) if isinstance(state.reportData, dict) else {})
    cover_data: Dict[str, Any] = {} if rpt_invalid else (dict(state.coverData) if isinstance(state.coverData, dict) else {})
    report_no_data: Dict[str, Any] = (
        {} if rpt_invalid else (dict(state.reportNoData) if isinstance(state.reportNoData, dict) else {})
    )
    report_no: str = "" if rpt_invalid else str(state.reportNo or "")
    entrust_no: str = "" if rpt_invalid else str(state.entrustNo or "")
    task_no: str = "" if rpt_invalid else str(state.taskNo or "")
    sample_no: str = "" if rpt_invalid else str(state.sampleNo or "")

    origin_texts: List[Any] = [] if origin_all_invalid else _drop_invalid_files(state.originTexts, invalid_indexes)
    origin_base: List[Any] = [] if origin_all_invalid else _drop_invalid_files(state.originBaseData, invalid_indexes)
    origin_no: List[Any] = [] if origin_all_invalid else _drop_invalid_files(state.originNoData, invalid_indexes)
    origin_library: List[Any] = [] if origin_all_invalid else _drop_invalid_files(state.originLibrary, invalid_indexes)
    standard_codes: List[Any] = [] if origin_all_invalid else list(state.standardCodes or [])
    check_date: str = "" if origin_all_invalid else str(state.checkDate or "")

    logger.info(
        "有效性过滤完成：报告无效=%s，原始记录整体无效=%s，剔除无效文件=%s，剩余报告文本 %d 字符 / 原始记录 %d 份",
        rpt_invalid,
        origin_all_invalid,
        invalid_indexes,
        len(report_text),
        len(origin_base),
    )

    return ValidityFilterOutput(
        reportText=report_text,
        reportData=report_data,
        coverData=cover_data,
        reportNoData=report_no_data,
        reportNo=report_no,
        entrustNo=entrust_no,
        taskNo=task_no,
        sampleNo=sample_no,
        originTexts=origin_texts,
        originBaseData=origin_base,
        originNoData=origin_no,
        originLibrary=origin_library,
        standardCodes=standard_codes,
        checkDate=check_date,
    )

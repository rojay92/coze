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

NUMBER_KEYS = ("reportNo", "entrustNo", "taskNo", "sampleNo")


def _first_number_value(number_data: dict, key: str = "reportNo") -> str:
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


def _build_report_id(report_no: str, report_text: str) -> str:
    """生成报告业务ID：优先使用报告编号；无编号时按报告文本前 64 字符生成稳定ID。

    该 ID 在编号抽取阶段统一产出，使并行的「报告抽取」与「原始记录抽取」两条分支
    共用同一个关联键，避免原始记录侧拿到空 reportId。
    """
    no = (report_no or "").strip()
    if no:
        return no
    return f"RP{abs(hash((report_text or '')[:64]))}"


def number_extract_node(
    state: NumberExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> NumberExtractOutput:
    """
    title: 报告编号抽取
    desc: 从报告全文中抽取报告编号、委托编号、任务编号、样品编号四类编号，分别输出 reportNo/entrustNo/taskNo/sampleNo（各取首个非空值），找不到返回空字符串，禁止编造
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )
    if not report_text or not report_text.strip():
        logger.warning("报告文本为空，编号抽取返回空结果")
        return NumberExtractOutput(
            reportId=_build_report_id("", report_text),
            reportNo="", entrustNo="", taskNo="", sampleNo="",
        )

    result = call_review_llm(ctx, config, {"reportText": report_text})
    number_data = _normalize_number_data(result)

    rpt_no = _first_number_value(number_data, "reportNo")
    entrust_no = _first_number_value(number_data, "entrustNo")
    task_no = _first_number_value(number_data, "taskNo")
    sample_no = _first_number_value(number_data, "sampleNo")
    total = sum(len(number_data.get(key, [])) for key in NUMBER_KEYS)
    logger.info(
        f"编号抽取完成，共抽取 {total} 个编号，报告编号(reportNo)={rpt_no or '未抽取到'}"
        f"，委托编号={entrust_no or '空'}，任务编号={task_no or '空'}，样品编号={sample_no or '空'}"
    )
    return NumberExtractOutput(
        reportId=_build_report_id(rpt_no, report_text),
        reportNo=rpt_no, entrustNo=entrust_no, taskNo=task_no, sampleNo=sample_no,
    )

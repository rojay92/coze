"""委托单/原始记录结构化数据抽取节点：从委托单、原始记录文本中抽取审核所需结构化数据"""
import json
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import AuxStructuredExtractInput, AuxStructuredExtractOutput
from graphs.nodes._llm_helper import call_review_llm

logger = logging.getLogger(__name__)


def aux_structured_extract_node(
    state: AuxStructuredExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> AuxStructuredExtractOutput:
    """
    title: 委托单及原始记录结构化数据抽取
    desc: 调用大模型从委托单、原始记录全文文本中分别抽取需要审核的结构化数据，与报告通过 report_id 关联
    integrations: 大语言模型
    """
    ctx = runtime.context

    result = call_review_llm(
        ctx, config,
        up_params={
            "report_id": state.report_id,
            "commission_text": state.commission_text or "",
            "original_record_text": state.original_record_text or "",
        },
    )

    if not isinstance(result, dict) or result.get("raw"):
        logger.warning(f"委托单/原始记录结构化抽取未返回有效JSON: {str(result)[:200]}")
        result = {}

    commission_data = result.get("commission") or {}
    record_data = result.get("original_record") or {}
    if not isinstance(commission_data, dict):
        commission_data = {}
    if not isinstance(record_data, dict):
        record_data = {}

    # 仅当对应文本存在且有实际抽取字段时，补充 report_id 关联并保留；空文本保持空对象
    commission_data = dict(commission_data)
    if state.commission_text.strip() and commission_data:
        commission_data["report_id"] = state.report_id
    else:
        commission_data = {}
    record_data = dict(record_data)
    if state.original_record_text.strip() and record_data:
        record_data["report_id"] = state.report_id
    else:
        record_data = {}

    return AuxStructuredExtractOutput(
        commission_structured_data=commission_data,
        original_record_structured_data=record_data,
    )
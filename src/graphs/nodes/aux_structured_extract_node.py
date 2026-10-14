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

    # 委托单和原始记录均无内容时，直接返回空结构化数据，不调用 LLM，避免幻觉数据污染下游
    entrust_empty = not state.entrust_text or not state.entrust_text.strip()
    record_empty = not state.original_record_text or not state.original_record_text.strip()
    if entrust_empty and record_empty:
        return AuxStructuredExtractOutput(
            entrust_structured_data={},
            original_record_structured_data={},
        )

    result = call_review_llm(
        ctx, config,
        up_params={
            "report_id": state.report_id,
            "commission_text": state.entrust_text or "",
            "original_record_text": state.original_record_text or "",
        },
    )

    if not isinstance(result, dict) or result.get("raw"):
        logger.warning(f"委托单/原始记录结构化抽取未返回有效JSON: {str(result)[:200]}")
        result = {}

    entrust_data = result.get("commission") or {}
    record_data = result.get("original_record") or {}
    if not isinstance(entrust_data, dict):
        entrust_data = {}
    if not isinstance(record_data, dict):
        record_data = {}

    # 仅当对应文本存在且有实际抽取字段时，补充 report_id 关联并保留；空文本保持空对象
    entrust_data = dict(entrust_data)
    if state.entrust_text.strip() and entrust_data:
        entrust_data["report_id"] = state.report_id
    else:
        entrust_data = {}
    record_data = dict(record_data)
    if state.original_record_text.strip() and record_data:
        record_data["report_id"] = state.report_id
    else:
        record_data = {}

    return AuxStructuredExtractOutput(
        entrust_structured_data=entrust_data,
        original_record_structured_data=record_data,
    )
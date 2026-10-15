"""委托单/原始记录结构化数据抽取节点：从委托单、原始记录文本中抽取审核所需结构化数据"""
import json
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import AuxStructuredExtractInput, AuxStructuredExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import fetch_full_text_from_knowledge

logger = logging.getLogger(__name__)


def aux_structured_extract_node(
    state: AuxStructuredExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> AuxStructuredExtractOutput:
    """
    title: 委托单及原始记录结构化数据抽取
    desc: 从知识库读取委托单、原始记录内容（解析仅在 extract_inputs 中执行一次），调用大模型分别抽取需要审核的结构化数据，与报告通过 report_id 关联
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 优先从知识库读取委托单/原始记录内容；解析文档只在 extract_inputs 节点执行一次
    entrust_text = fetch_full_text_from_knowledge(ctx, state.entrust_library, title="委托单")
    if not entrust_text.strip():
        entrust_text = state.entrust_text or ""
        if state.entrust_library:
            logger.info("知识库未返回委托单内容，回退到 state.entrust_text")

    original_record_text = fetch_full_text_from_knowledge(ctx, state.original_records_library, title="原始记录")
    if not original_record_text.strip():
        original_record_text = state.original_record_text or ""
        if state.original_records_library:
            logger.info("知识库未返回原始记录内容，回退到 state.original_record_text")

    # 委托单和原始记录均无内容时，直接返回空结构化数据，不调用 LLM，避免幻觉数据污染下游
    entrust_empty = not entrust_text or not entrust_text.strip()
    record_empty = not original_record_text or not original_record_text.strip()
    if entrust_empty and record_empty:
        return AuxStructuredExtractOutput(
            entrust_structured_data={},
            original_record_structured_data={},
        )

    result = call_review_llm(
        ctx, config,
        up_params={
            "report_id": state.report_id,
            "commission_text": entrust_text,
            "original_record_text": original_record_text,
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
    if entrust_text.strip() and entrust_data:
        entrust_data["report_id"] = state.report_id
    else:
        entrust_data = {}
    record_data = dict(record_data)
    if original_record_text.strip() and record_data:
        record_data["report_id"] = state.report_id
    else:
        record_data = {}

    return AuxStructuredExtractOutput(
        entrust_structured_data=entrust_data,
        original_record_structured_data=record_data,
    )
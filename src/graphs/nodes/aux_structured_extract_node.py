"""原始记录基础数据抽取节点：从原始记录文本中抽取审核所需结构化数据"""
import json
import logging
from typing import Any, Dict, List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import AuxStructuredExtractInput, AuxStructuredExtractOutput
from graphs.nodes._llm_helper import call_review_llm, safe_call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._audit_utils import clip_for_llm, origin_text_available

logger = logging.getLogger(__name__)


def aux_structured_extract_node(
    state: AuxStructuredExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> AuxStructuredExtractOutput:
    """
    title: 原始记录基础数据抽取
    desc: 按"已解析文本 > 知识库"的顺序获取原始记录内容，调用大模型抽取需要审核的结构化数据，与报告通过 report_id 关联。文档主解析只在 extract_inputs 节点执行一次。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 没有原始记录 / 原始记录全部无效：直接跳过，不调用大模型、不输出任何结构化结果
    if not origin_text_available(state.originTexts):
        logger.info("未提供有效原始记录，跳过原始记录基础数据抽取")
        return AuxStructuredExtractOutput(originBaseData={})

    # 统一文档内容获取策略：优先复用已解析文本，其次知识库
    original_record_text = resolve_document_text(
        ctx,
        text="\n\n".join([t for t in (state.originTexts or []) if t and t.strip()]),
        library_ids=state.originLibrary,
        title="原始记录",
    )

    # 原始记录无内容时，直接返回空结构化数据，不调用 LLM，避免幻觉数据污染下游
    record_empty = not original_record_text or not original_record_text.strip()
    if record_empty:
        return AuxStructuredExtractOutput(
            originBaseData={},
        )

    result, llm_error = safe_call_review_llm(
        ctx, config,
        up_params={
            "reportId": state.reportId,
            "originTexts": clip_for_llm(original_record_text, title="原始记录全文"),
        },
    )
    if llm_error:
        logger.error("原始记录结构化抽取调用大模型失败: %s", llm_error)

    if not isinstance(result, dict) or result.get("raw"):

        logger.warning(f"原始记录结构化抽取未返回有效JSON: {str(result)[:200]}")
        result = {}

    record_data = result.get("originRecordData") or {}
    if not isinstance(record_data, dict):
        record_data = {}

    # 仅当对应文本存在且有实际抽取字段时，补充 report_id 关联并保留；空文本保持空对象
    record_data = dict(record_data)
    if original_record_text.strip() and record_data:
        record_data["reportId"] = state.reportId
    else:
        record_data = {}

    return AuxStructuredExtractOutput(
        originBaseData=record_data,
    )

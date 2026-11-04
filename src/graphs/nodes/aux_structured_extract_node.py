"""原始记录基础数据抽取节点：从原始记录文本中抽取审核所需结构化数据"""
import json
import logging
from typing import Any, Dict, List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import AuxStructuredExtractInput, AuxStructuredExtractOutput
from graphs.nodes._llm_helper import call_review_llm, safe_call_review_llm
from graphs.nodes._doc_text_cache import read_doc_texts
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._audit_utils import clip_for_llm, origin_text_available  # noqa: F401 - clip_for_llm 兼容历史引用
from graphs.nodes._anchor_helper import field_level_excerpt

logger = logging.getLogger(__name__)

# 输入瘦身的片段预算：开头（表头/基本信息） / 结尾（结论/签署） / 关键字段锚点窗口
AUX_HEAD_CHARS = 2400
AUX_TAIL_CHARS = 600
AUX_ANCHOR_CHARS = 3000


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
        text="\n\n".join(read_doc_texts(state.originTexts)),
        library_ids=state.originLibrary,
        title="原始记录",
    )

    # 原始记录无内容时，直接返回空结构化数据，不调用 LLM，避免幻觉数据污染下游
    record_empty = not original_record_text or not original_record_text.strip()
    if record_empty:
        return AuxStructuredExtractOutput(
            originBaseData={},
        )

    # 输入瘦身：原始记录全文（可达数万字）替换为「开头 + 关键字段锚点 + 结尾」片段
    excerpt_text: str = field_level_excerpt(
        original_record_text,
        head_chars=AUX_HEAD_CHARS,
        tail_chars=AUX_TAIL_CHARS,
        anchor_chars=AUX_ANCHOR_CHARS,
    )
    logger.info(
        "原始记录结构化抽取输入瘦身：原文 %d 字符 → 片段 %d 字符（压缩 %.1f%%）",
        len(original_record_text),
        len(excerpt_text),
        (1 - len(excerpt_text) / max(1, len(original_record_text))) * 100,
    )

    result, llm_error = safe_call_review_llm(
        ctx, config,
        up_params={
            "reportId": state.reportId,
            "originTexts": excerpt_text,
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

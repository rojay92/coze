"""原始记录基础数据抽取节点：一次大模型调用同时产出基础数据与仪器清单（正则结果作为先验）"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import AuxStructuredExtractInput, AuxStructuredExtractOutput
from graphs.nodes._llm_helper import safe_call_review_llm
from graphs.nodes._doc_text_cache import read_doc_texts
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._audit_utils import clip_for_llm, origin_text_available  # noqa: F401 - clip_for_llm 兼容历史引用
from graphs.nodes._anchor_helper import field_level_excerpt
from graphs.nodes._equipment_extract_helper import (
    dedup_pairs,
    merge_equipment,
    prior_text,
    regex_extract,
    to_equipment_codes,
    to_equipment_list,
)

logger = logging.getLogger(__name__)

# 输入瘦身的片段预算：开头（表头/基本信息） / 结尾（结论/签署） / 关键字段锚点窗口
AUX_HEAD_CHARS = 2400
AUX_TAIL_CHARS = 600
AUX_ANCHOR_CHARS = 3000


def _empty_output() -> AuxStructuredExtractOutput:
    """空原始记录时的统一输出：不产生任何结构化数据与仪器清单"""
    return AuxStructuredExtractOutput(
        originBaseData={}, equipmentCodes=[], equipmentList=[]
    )


def aux_structured_extract_node(
    state: AuxStructuredExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> AuxStructuredExtractOutput:
    """
    title: 原始记录基础数据抽取（含仪器清单）
    desc: 一次大模型调用同时产出基础数据与仪器清单：先按"主要仪器设备名称及编号"锚点做零 token 正则抽取，把命中结果作为先验清单注入提示词，模型保留先验并补全其余仪器；输出 originBaseData（含合并后的 equipment）、equipmentCodes、equipmentList，供原始记录侧汇聚与仪器获取(LIMS)使用。文档主解析只在 extract_inputs 节点执行一次。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 没有原始记录 / 原始记录全部无效：直接跳过，不调用大模型、不输出任何结构化结果
    if not origin_text_available(state.originTexts):
        logger.info("未提供有效原始记录，跳过原始记录基础数据抽取")
        return _empty_output()

    # 仪器正则先验只用已解析全文（保留表格结构）；基础抽取沿用"已解析文本 > 知识库"策略
    full_text: str = "\n\n".join(read_doc_texts(state.originTexts))
    original_record_text: str = resolve_document_text(
        ctx,
        text=full_text,
        library_ids=state.originLibrary,
        title="原始记录",
    )

    # 原始记录无内容时，直接返回空结构化数据，不调用 LLM，避免幻觉数据污染下游
    if not original_record_text or not original_record_text.strip():
        logger.info("原始记录无可用文本，跳过结构化抽取")
        return _empty_output()

    # 1) 正则先验（零 token）：锚点段落 + "仪器编号" 单元格两种形态
    regex_items: List[Dict[str, str]] = dedup_pairs(
        regex_extract(full_text if full_text.strip() else original_record_text)
    )
    logger.info(
        "原始记录仪器正则先验命中 %d 台: %s",
        len(regex_items),
        [item.get("no") for item in regex_items],
    )

    # 2) 输入瘦身：原始记录全文（可达数万字）替换为「开头 + 关键字段锚点 + 结尾」片段
    excerpt_text: str = field_level_excerpt(
        original_record_text,
        head_chars=AUX_HEAD_CHARS,
        tail_chars=AUX_TAIL_CHARS,
        anchor_chars=AUX_ANCHOR_CHARS,
    )
    logger.info(
        "原始记录基础数据抽取输入瘦身：原文 %d 字符 → 片段 %d 字符（压缩 %.1f%%）",
        len(original_record_text),
        len(excerpt_text),
        (1 - len(excerpt_text) / max(1, len(original_record_text))) * 100,
    )

    # 3) 单次大模型调用：基础数据 + 仪器清单（正则先验注入，模型只做保留与补齐）
    result, llm_error = safe_call_review_llm(
        ctx,
        config,
        up_params={
            "reportId": state.reportId,
            "originTexts": excerpt_text,
            "equipmentPrior": prior_text(regex_items),
        },
    )
    if llm_error:
        logger.error("原始记录基础数据抽取调用大模型失败: %s", llm_error)

    if not isinstance(result, dict) or result.get("raw"):
        logger.warning(f"原始记录基础数据抽取未返回有效JSON: {str(result)[:200]}")
        result = {}

    record_data: Any = result.get("originRecordData") or {}
    if not isinstance(record_data, dict):
        record_data = {}

    # 4) 合并仪器清单：正则先验优先，模型补全名称/型号/检定信息与先验之外仪器
    model_equipment: Any = record_data.get("equipment")
    merged_items: List[Dict[str, str]] = merge_equipment(
        regex_items,
        model_equipment if isinstance(model_equipment, list) else [],
    )
    logger.info(
        "原始记录仪器清单合并后 %d 台: %s",
        len(merged_items),
        [item.get("equipmentNo") for item in merged_items],
    )

    record_data = dict(record_data)
    # 仅在模型返回有效结构化数据时写回合并清单：模型失败时保持 originBaseData 为空，
    # 由下游沿用正文兜底，避免"只有仪器"的半成品数据被误当作完整原始记录
    if merged_items and record_data:
        record_data["equipment"] = merged_items

    if original_record_text.strip() and record_data:
        record_data["reportId"] = state.reportId
    else:
        record_data = {}

    return AuxStructuredExtractOutput(
        originBaseData=record_data,
        equipmentCodes=to_equipment_codes(merged_items),
        equipmentList=to_equipment_list(merged_items),
    )

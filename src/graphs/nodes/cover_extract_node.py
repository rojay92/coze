"""封面抽取节点：判断报告开头是否为封面，提取封面13个关键字段"""
import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverExtractInput, CoverExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)

# docx 文本无分页信息，取报告开头片段作为封面候选区
COVER_SEGMENT_LEN = 800


def _normalize_cover_data(result: Any) -> dict:
    """规范化封面抽取结果：{is_cover: bool, cover_data: {...}}"""
    if not isinstance(result, dict) or result.get("raw"):
        logger.warning("封面抽取未返回有效JSON，按非封面处理")
        return {"is_cover": False, "message": "封面抽取未返回有效结果"}

    is_cover = result.get("is_cover")
    if is_cover is True:
        cover_data = result.get("cover_data")
        if isinstance(cover_data, dict):
            return {"is_cover": True, "cover_data": cover_data}
        return {"is_cover": False, "message": "封面抽取缺少 cover_data"}

    message = str(result.get("message", "") or "第一页不是检测报告封面")
    return {"is_cover": False, "message": message}


def cover_extract_node(
    state: CoverExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CoverExtractOutput:
    """
    title: 报告封面抽取
    desc: 判断报告开头片段是否为检测报告封面（满足2条及以上封面特征），是则提取封面13字段（报告编号/工程名称/委托单位/样品名称/样品编号/规格型号/生产厂家/委托日期/检测日期/检测项目/签发日期/检测单位/检测类别），字段不存在不输出，禁止从内页补全
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_text = resolve_document_text(
        ctx,
        text=state.report_text,
        library_ids=state.report_library,
        title="报告",
    )
    if not report_text or not report_text.strip():
        logger.warning("报告文本为空，封面抽取返回非封面")
        return CoverExtractOutput(cover_extract_data={"is_cover": False, "message": "报告文本为空"})

    cover_segment = report_text[:COVER_SEGMENT_LEN]
    result = call_review_llm(ctx, config, {"cover_segment": cover_segment})
    cover_extract_data = _normalize_cover_data(result)

    if cover_extract_data.get("is_cover"):
        logger.info(f"封面抽取完成：识别为封面，提取 {len(cover_extract_data.get('cover_data', {}))} 个字段")
    else:
        logger.info("封面抽取完成：报告开头不是封面")
    return CoverExtractOutput(cover_extract_data=cover_extract_data)

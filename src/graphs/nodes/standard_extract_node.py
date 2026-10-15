"""标准抽取节点：从报告全文中抽取全部检测依据标准（编号+名称）"""
import logging
from typing import Any, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import StandardExtractInput, StandardExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)


def _normalize_standards(result: Any) -> dict:
    """规范化标准抽取结果：{detection_standards: [标准编号字符串列表]}"""
    if not isinstance(result, dict) or result.get("raw"):
        logger.warning("标准抽取未返回有效JSON")
        return {"detection_standards": []}

    raw = result.get("detection_standards")
    standards: List[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                standards.append(item.strip())
            elif isinstance(item, dict):
                text = str(item.get("编号", "") or item.get("标准编号", "") or item.get("name", "") or "").strip()
                if text:
                    standards.append(text)
    return {"detection_standards": standards}


def standard_extract_node(
    state: StandardExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StandardExtractOutput:
    """
    title: 检测依据标准抽取
    desc: 从报告全文识别检测依据/试验依据/方法标准/执行标准/检验依据五类字段中的全部标准编号和名称，报告写什么提取什么，禁止补充，找不到返回空数组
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
        logger.warning("报告文本为空，标准抽取返回空结果")
        return StandardExtractOutput(standards_data={"detection_standards": []})

    result = call_review_llm(ctx, config, {"report_text": report_text})
    standards_data = _normalize_standards(result)

    logger.info(f"标准抽取完成，共抽取 {len(standards_data.get('detection_standards', []))} 项标准")
    return StandardExtractOutput(standards_data=standards_data)

"""原始记录基础数据抽取节点"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordBasicExtractInput, RecordBasicExtractOutput
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._llm_helper import call_review_llm

logger = logging.getLogger(__name__)


def record_basic_extract_node(
    state: RecordBasicExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> RecordBasicExtractOutput:
    """
    title: 原始记录基础数据抽取
    desc: 从原始记录中专门抽取工程与委托基础信息（工程名称、委托/建设/施工/监理单位、检测类别、工程部位、设计等级、检测依据、检测与环境信息、见证人等），与仪器清单抽取、实验数据抽取并行执行。
    integrations: 大语言模型
    """
    ctx = runtime.context

    origin_text = resolve_document_text(
        ctx,
        text="\n\n".join([t for t in (state.originTexts or []) if t and t.strip()]),
        library_ids=state.originLibrary,
        title="原始记录",
    )

    if not origin_text or not origin_text.strip():
        logger.info("原始记录基础数据抽取：原始记录无内容，跳过 LLM 调用")
        return RecordBasicExtractOutput(recordBasicData={})

    result = call_review_llm(
        ctx,
        config,
        up_params={
            "reportNo": state.reportNo,
            "originTexts": origin_text,
        },
    )

    if not isinstance(result, dict) or result.get("raw"):
        logger.warning(f"原始记录基础数据抽取未返回有效JSON: {str(result)[:200]}")
        return RecordBasicExtractOutput(recordBasicData={})

    basic_data = result.get("recordBasicData") or result
    if not isinstance(basic_data, dict):
        basic_data = {}

    test_basis = basic_data.get("testBasis")
    if not isinstance(test_basis, list):
        basic_data = dict(basic_data)
        basic_data["testBasis"] = []

    return RecordBasicExtractOutput(recordBasicData=dict(basic_data))

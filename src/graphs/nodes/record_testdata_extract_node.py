"""原始记录实验数据抽取节点"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordTestDataExtractInput, RecordTestDataExtractOutput
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._llm_helper import call_review_llm

logger = logging.getLogger(__name__)


def record_testdata_extract_node(
    state: RecordTestDataExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> RecordTestDataExtractOutput:
    """
    title: 原始记录实验数据抽取
    desc: 从原始记录中专门抽取"实验数据"部分（检测项目、设计等级、检测依据、逐行实测数据、判定结论），与仪器清单抽取、基础数据抽取并行执行，互不依赖。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 统一文档内容获取策略：优先复用 extract_inputs 已解析文本，其次知识库
    origin_text = resolve_document_text(
        ctx,
        text="\n\n".join([t for t in (state.originTexts or []) if t and t.strip()]),
        library_ids=state.originLibrary,
        title="原始记录",
    )

    if not origin_text or not origin_text.strip():
        logger.info("原始记录实验数据抽取：原始记录无内容，跳过 LLM 调用")
        return RecordTestDataExtractOutput(recordTestData={})

    result = call_review_llm(
        ctx,
        config,
        up_params={
            "reportNo": state.reportNo,
            "originTexts": origin_text,
        },
    )

    if not isinstance(result, dict) or result.get("raw"):
        logger.warning(f"原始记录实验数据抽取未返回有效JSON: {str(result)[:200]}")
        return RecordTestDataExtractOutput(recordTestData={})

    test_data = result.get("recordTestData") or result
    if not isinstance(test_data, dict):
        test_data = {}

    data_rows = test_data.get("dataRows")
    if not isinstance(data_rows, list):
        test_data = dict(test_data)
        test_data["dataRows"] = []

    return RecordTestDataExtractOutput(recordTestData=dict(test_data))

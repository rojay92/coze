"""审核节点：错别字与语言逻辑审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import TypoLogicAuditInput, TypoLogicAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text


def typo_logic_audit_node(state: TypoLogicAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> TypoLogicAuditOutput:
    """
    title: 错别字与语言逻辑审核
    desc: 按"已解析文本 > 知识库 > 重新解析URL"的顺序获取报告内容，审核检测报告全文中的错别字、语病、语句不通、前后矛盾及逻辑不连贯问题。文档主解析只在 extract_inputs 节点执行一次。
    integrations: 大语言模型
    """
    ctx = runtime.context
    report_text = resolve_document_text(
        ctx,
        text=state.report_text,
        library_ids=state.report_library,
        file_url=state.report_url,
        title="报告",
    )
    result = call_review_llm(ctx, config, {"report_text": report_text})
    return TypoLogicAuditOutput(typo_result=result)

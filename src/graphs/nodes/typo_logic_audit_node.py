"""审核节点：错别字与语言逻辑审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import TypoLogicAuditInput, TypoLogicAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import fetch_full_text_from_knowledge


def typo_logic_audit_node(state: TypoLogicAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> TypoLogicAuditOutput:
    """
    title: 错别字与语言逻辑审核
    desc: 从知识库读取报告内容（解析仅在 extract_inputs 中执行一次），审核检测报告全文中的错别字、语病、语句不通、前后矛盾及逻辑不连贯问题
    integrations: 大语言模型
    """
    ctx = runtime.context
    report_text = fetch_full_text_from_knowledge(ctx, state.report_library, title="报告")
    if not report_text.strip():
        report_text = state.report_text or ""
    result = call_review_llm(ctx, config, {"report_text": report_text})
    return TypoLogicAuditOutput(typo_result=result)
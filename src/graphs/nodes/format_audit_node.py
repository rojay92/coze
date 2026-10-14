"""审核节点：报告文档格式审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import FormatAuditInput, FormatAuditOutput
from graphs.nodes._llm_helper import call_review_llm


def format_audit_node(state: FormatAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> FormatAuditOutput:
    """
    title: 文档格式审核
    desc: 审核报告的页眉页脚、页码连续性、必要章节完整性、章节序号、章节编排逻辑、排版格式等是否符合规范
    integrations: 大语言模型
    """
    ctx = runtime.context
    result = call_review_llm(ctx, config, {"report_text": state.report_text, "report_meta": state.report_meta, "structured_data": state.structured_data})
    return FormatAuditOutput(format_result=result)
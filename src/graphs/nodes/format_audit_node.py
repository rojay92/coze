"""审核节点：报告格式规范与完整性审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import FormatAuditInput, FormatAuditOutput
from graphs.nodes._llm_helper import call_review_llm


def format_audit_node(state: FormatAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> FormatAuditOutput:
    """
    title: 格式规范与完整性审核
    desc: 审核封面与系统数据一致性、页眉页脚、页码、必要章节、章节序号及连续性、错别字、语句不通、前后不一致、格式异常
    integrations: 大语言模型
    """
    ctx = runtime.context
    result = call_review_llm(ctx, config, {"report_text": state.report_text, "report_meta": state.report_meta})
    return FormatAuditOutput(format_result=result)
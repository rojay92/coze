"""审核节点：标准规范审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StandardAuditInput, StandardAuditOutput
from graphs.nodes._llm_helper import call_review_llm


def standard_audit_node(state: StandardAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> StandardAuditOutput:
    """
    title: 标准规范审核
    desc: 根据标准废止状态判断标准是否可用，根据规范标准判断标准是否适配
    integrations: 大语言模型
    """
    ctx = runtime.context
    result = call_review_llm(ctx, config, {"report_text": state.report_text, "reference_data": state.reference_data})
    return StandardAuditOutput(standard_result=result)
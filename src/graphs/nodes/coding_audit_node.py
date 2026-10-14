"""审核节点：编码规则审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import CodingAuditInput, CodingAuditOutput
from graphs.nodes._llm_helper import call_review_llm


def coding_audit_node(state: CodingAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> CodingAuditOutput:
    """
    title: 编码规则审核
    desc: 根据编码规则文件判断委托编号、样品编号、报告编号等是否合规
    integrations: 大语言模型
    """
    ctx = runtime.context
    result = call_review_llm(ctx, config, {
        "report_text": state.report_text,
        "commission_text": state.commission_text,
        "original_record_text": state.original_record_text,
        "reference_data": state.reference_data,
    })
    return CodingAuditOutput(coding_result=result)
"""审核节点：仪器设备审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import InstrumentAuditInput, InstrumentAuditOutput
from graphs.nodes._llm_helper import call_review_llm


def instrument_audit_node(state: InstrumentAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> InstrumentAuditOutput:
    """
    title: 仪器设备审核
    desc: 根据检定有效期判断仪器是否超期，根据规范标准判断仪器是否适配
    integrations: 大语言模型
    """
    ctx = runtime.context
    result = call_review_llm(ctx, config, {
        "report_text": state.report_text,
        "original_record_text": state.original_record_text,
        "reference_data": state.reference_data,
    })
    return InstrumentAuditOutput(instrument_result=result)
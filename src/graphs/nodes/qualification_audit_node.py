"""审核节点：机构资质范围（超资质检测项目）预审"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import QualificationAuditInput, QualificationAuditOutput
from graphs.nodes._llm_helper import call_review_llm


def qualification_audit_node(state: QualificationAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> QualificationAuditOutput:
    """
    title: 资质范围预审
    desc: 依据机构资质范围（检测能力附表）与从委托单提取的检测项目自动比对，识别并提示超资质（超范围）检测项目，作为报告审核的前置校验
    integrations: 大语言模型
    """
    ctx = runtime.context
    result = call_review_llm(ctx, config, {
        "report_text": state.report_text,
        "commission_text": state.commission_text,
        "reference_data": state.reference_data,
    })
    return QualificationAuditOutput(qualification_result=result)
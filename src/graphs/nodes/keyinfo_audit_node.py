"""审核节点：关键信息一致性审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import KeyinfoAuditInput, KeyinfoAuditOutput
from graphs.nodes._llm_helper import call_review_llm


def keyinfo_audit_node(state: KeyinfoAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> KeyinfoAuditOutput:
    """
    title: 关键信息一致性审核
    desc: 对工程信息、参建单位名称、检测依据、人员证书编号、职称等关键信息进行一致性审核
    integrations: 大语言模型
    """
    ctx = runtime.context
    result = call_review_llm(ctx, config, {"report_text": state.report_text, "reference_data": state.reference_data})
    return KeyinfoAuditOutput(keyinfo_result=result)
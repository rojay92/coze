"""审核节点：委托单交叉比对审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import CommissionCrosscheckInput, CommissionCrosscheckOutput
from graphs.nodes._llm_helper import call_review_llm


def commission_crosscheck_node(state: CommissionCrosscheckInput, config: RunnableConfig, runtime: Runtime[Context]) -> CommissionCrosscheckOutput:
    """
    title: 委托单交叉比对审核
    desc: 关联委托单，对委托单与报告进行交叉比对，重点审核工程信息、参建单位、人员信息、检测项目及日期的一致性，确保业务数据闭环可追溯
    integrations: 大语言模型
    """
    ctx = runtime.context
    result = call_review_llm(ctx, config, {
        "report_text": state.report_text,
        "commission_text": state.commission_text,
        "reference_data": state.reference_data,
    })
    return CommissionCrosscheckOutput(commission_result=result)
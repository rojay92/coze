"""审核节点：原始记录三方交叉比对审核（含日期逻辑）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordCrosscheckInput, RecordCrosscheckOutput
from graphs.nodes._llm_helper import call_review_llm


def record_crosscheck_node(state: RecordCrosscheckInput, config: RunnableConfig, runtime: Runtime[Context]) -> RecordCrosscheckOutput:
    """
    title: 原始记录三方交叉比对审核
    desc: 关联原始记录，对原始记录、报告、委托单三方进行交叉比对，重点审核检测结果、检测标准、仪器设备、检测参与人员及日期的一致性，并核查日期逻辑问题，确保业务数据闭环可追溯
    integrations: 大语言模型
    """
    ctx = runtime.context
    result = call_review_llm(ctx, config, {
        "report_text": state.report_text,
        "commission_text": state.commission_text,
        "original_record_text": state.original_record_text,
        "reference_data": state.reference_data,
    })
    return RecordCrosscheckOutput(record_result=result)
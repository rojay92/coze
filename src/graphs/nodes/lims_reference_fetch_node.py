"""LIMS 参考数据获取节点：从 LIMS 系统获取人员、仪器、标准、编码规则、资质范围等参考数据"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsReferenceFetchInput, LimsReferenceFetchOutput
from graphs.nodes._lims_reference_helper import fetch_all_reference_data


def lims_reference_fetch_node(
    state: LimsReferenceFetchInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsReferenceFetchOutput:
    """
    title: LIMS参考数据获取
    desc: 从 LIMS 系统获取审核所需的参考数据（人员、仪器、标准、编码规则、资质范围）
    integrations: Coze工作流
    """
    ctx = runtime.context
    data = fetch_all_reference_data(state.report_no or None)
    return LimsReferenceFetchOutput(lims_reference_data=data)

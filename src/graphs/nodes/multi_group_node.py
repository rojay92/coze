"""多源数据审核分组透传节点（子维度审核结果直接汇聚到汇总节点）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import MultiGroupInput, MultiGroupOutput


def multi_group_node(state: MultiGroupInput, config: RunnableConfig, runtime: Runtime[Context]) -> MultiGroupOutput:
    """
    title: 多源数据审核分组
    desc: 透传节点，用于画布分组展示，子维度审核（完整性/委托单一致/原始记录一致/日期逻辑）作为分支挂在下方，结果直接汇聚到汇总节点
    """
    return MultiGroupOutput()

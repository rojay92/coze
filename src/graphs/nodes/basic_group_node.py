"""基础信息审核分组透传节点（子维度审核结果直接汇聚到汇总节点）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import BasicGroupInput, BasicGroupOutput


def basic_group_node(state: BasicGroupInput, config: RunnableConfig, runtime: Runtime[Context]) -> BasicGroupOutput:
    """
    title: 基础信息审核分组
    desc: 透传节点，用于画布分组展示，子维度审核（封面/格式（含错别字与语言逻辑）/关键信息）作为分支挂在下方，结果直接汇聚到汇总节点
    """
    return BasicGroupOutput()

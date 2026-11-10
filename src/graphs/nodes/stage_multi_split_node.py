"""
    title: 多源数据维度分发
    desc: 扇出委托单基础信息一致性/原始记录一致性/日期逻辑三支，纯透传不产生数据
    """
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageMultiSplitInput


def stage_multi_split_node(state: StageMultiSplitInput, config: RunnableConfig, runtime: Runtime[Context]) -> StagePassOutput:
    """
    title: 多源数据审核分组
    desc: 透传节点，用于画布分组展示，子维度审核（委托单一致/原始记录一致/日期逻辑）作为分支挂在下方，结果直接汇聚到汇总节点
    """
    return StagePassOutput(stage="stage_multi_split")

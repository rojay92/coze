"""
    title: 基础信息维度分发
    desc: 按封面/格式/关键信息三个子维度扇出审核分支，纯透传不产生数据
    """
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageBasicSplitInput


def stage_basic_split_node(state: StageBasicSplitInput, config: RunnableConfig, runtime: Runtime[Context]) -> StagePassOutput:
    """
    title: 基础信息审核分组
    desc: 透传节点，用于画布分组展示，子维度审核（封面/格式（含错别字与语言逻辑）/关键信息）作为分支挂在下方，结果直接汇聚到汇总节点
    """
    return StagePassOutput(stage="stage_basic_split")

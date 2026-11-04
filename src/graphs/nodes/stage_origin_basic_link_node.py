"""
    title: 原始记录侧阶段占位
    desc: 单线占位：承接原始记录格式审核结果，纯透传不产生数据
    """
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageOriginBasicLinkInput


def stage_origin_basic_link_node(
    state: StageOriginBasicLinkInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 原始记录基础信息审核
    desc: 透传节点，用于画布分组展示。原始记录内容格式审核作为子维度挂在下方，结果汇聚到「原始记录基础信息审核汇聚」节点，不产生或修改任何数据
    """
    return StagePassOutput(stage="stage_origin_basic_link")

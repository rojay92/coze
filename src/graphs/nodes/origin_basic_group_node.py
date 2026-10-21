"""原始记录基础信息审核分组透传节点（原始记录侧子维度审核结果汇聚到原始记录分组汇聚节点）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import OriginBasicGroupInput, OriginBasicGroupOutput


def origin_basic_group_node(
    state: OriginBasicGroupInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OriginBasicGroupOutput:
    """
    title: 原始记录基础信息审核
    desc: 透传节点，用于画布分组展示。原始记录内容格式审核作为子维度挂在下方，结果汇聚到「原始记录基础信息审核汇聚」节点，不产生或修改任何数据
    """
    return OriginBasicGroupOutput()

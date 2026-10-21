"""报告基础信息审核分组透传节点（报告侧子维度审核结果汇聚到报告分组汇聚节点）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RptBasicGroupInput, RptBasicGroupOutput


def rpt_basic_group_node(
    state: RptBasicGroupInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptBasicGroupOutput:
    """
    title: 报告基础信息审核
    desc: 透传节点，用于画布分组展示。报告封面内容审核、报告文档内容格式审核、报告上下文一致性审核作为子维度挂在下方，结果汇聚到「报告基础信息审核汇聚」节点，不产生或修改任何数据
    """
    return RptBasicGroupOutput()

"""
    title: 报告侧阶段占位
    desc: 单线占位：承接报告文档切片入口，纯透传不产生数据
    """
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageRptBasicLinkInput


def stage_rpt_basic_link_node(
    state: StageRptBasicLinkInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 报告基础信息审核
    desc: 透传节点，用于画布分组展示。报告封面内容审核、报告文档内容格式审核、报告上下文一致性审核作为子维度挂在下方，结果汇聚到「报告基础信息审核汇聚」节点，不产生或修改任何数据
    """
    return StagePassOutput(stage="stage_rpt_basic_link")

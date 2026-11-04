"""
    title: 报告基础信息结果汇聚
    desc: 真汇聚节点：等待封面/格式/上下文一致性三项结果齐全后输出，防止重复执行
    """
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, JoinRptBasicInput


def join_rpt_basic_node(
    state: JoinRptBasicInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 报告基础信息审核汇聚
    desc: 等待「报告基础信息审核」分组下 3 个子维度审核（报告封面内容审核、报告文档内容格式审核、报告上下文一致性审核）全部完成后汇聚，仅做透传等待并写入完成标记，不产生或修改任何审核数据
    """
    return StagePassOutput(stage="join_rpt_basic")

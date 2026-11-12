"""
    title: 报告封面分支对齐
    desc: 超级步对齐占位：封面审核分支比文档内容审核分支浅 1 层，此处补齐深度后与格式/上下文审核同批汇聚，纯透传不产生数据
    """
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageRptCoverSyncInput


def stage_rpt_cover_sync_node(
    state: StageRptCoverSyncInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 报告封面审核分支对齐
    desc: 封面审核（依赖封面 LIMS 取数）比格式/上下文审核少一个超级步，直接与后两者合并到同一汇聚边会让汇聚节点先被短分支触发一次（半成品合并、节点重复执行）。本节点仅做超级步对齐透传，不产生或修改任何审核数据
    """
    return StagePassOutput(stage="stage_rpt_cover_sync")

"""
    title: 原始记录分组对齐
    desc: 超级步对齐占位：确保原始记录分支与报告分支同深度汇聚，纯透传不产生数据
    """
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageOriginBasicSyncInput


def stage_origin_basic_sync_node(
    state: StageOriginBasicSyncInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 原始记录基础信息审核汇聚
    desc: 等待「原始记录基础信息审核」分组下全部子维度审核完成（当前为原始记录内容格式审核），仅做透传等待并写入完成标记，不产生或修改任何审核数据
    """
    return StagePassOutput(stage="stage_origin_basic_sync")

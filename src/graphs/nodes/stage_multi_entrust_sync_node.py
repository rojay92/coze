"""
    title: 多源数据分组-委托单分支对齐
    desc: 超级步对齐占位：使委托单一致性审核分支与原始记录分支同深度汇聚，纯透传不产生数据
"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageMultiEntrustSyncInput


def stage_multi_entrust_sync_node(
    state: StageMultiEntrustSyncInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 多源数据分组-委托单分支对齐
    desc: 位于「委托单一致性审核」之后、多源分组汇聚之前的占位节点：仅做透传等待，不读取也不修改任何审核数据（其存在使三条分支汇聚时深度一致，避免汇聚边混用不同层级的节点）
    """
    return StagePassOutput(stage="stage_multi_entrust_sync")

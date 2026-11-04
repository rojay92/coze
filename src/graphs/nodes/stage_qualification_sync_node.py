from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageQualificationSyncInput


def stage_qualification_sync_node(
    state: StageQualificationSyncInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 资质分组对齐
    desc: 超级步对齐占位：确保资质分支与其余分组同深度汇聚，纯透传不产生数据
    """
    return StagePassOutput(stage="stage_qualification_sync")

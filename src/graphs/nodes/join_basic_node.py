from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, JoinBasicInput


def join_basic_node(
    state: JoinBasicInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 基础信息结果汇聚
    desc: 真汇聚节点：等待原始记录侧与报告侧基础信息审核结果齐全后统一向下游输出，防止并行分支重复执行
    """
    return StagePassOutput(stage="join_basic")

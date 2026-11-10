from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, JoinMultiInput


def join_multi_node(
    state: JoinMultiInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 多源数据结果汇聚
    desc: 真汇聚节点：等待委托单基础信息一致性/原始记录一致性/日期逻辑三项结果齐全后输出，防止重复执行
    """
    return StagePassOutput(stage="join_multi")

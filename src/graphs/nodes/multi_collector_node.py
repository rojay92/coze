from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import MultiCollectorInput, MultiCollectorOutput


def multi_collector_node(
    state: MultiCollectorInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> MultiCollectorOutput:
    """
    title: 多源数据审核分组汇聚
    desc: 等待多源数据审核分组下的完整性/委托单一致性/原始记录一致性/日期逻辑 4 个子维度审核全部完成后汇聚，仅做透传等待，不产生或修改任何数据
    """
    return MultiCollectorOutput()

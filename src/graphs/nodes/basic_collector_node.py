from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import BasicCollectorInput, BasicCollectorOutput


def basic_collector_node(
    state: BasicCollectorInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> BasicCollectorOutput:
    """
    title: 基础信息审核分组汇聚
    desc: 等待基础信息审核分组下的封面/格式（含错别字与语言逻辑）/关键信息 3 个子维度审核全部完成后汇聚，仅做透传等待，不产生或修改任何数据
    """
    return BasicCollectorOutput()

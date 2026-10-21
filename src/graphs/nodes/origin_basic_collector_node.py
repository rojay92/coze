"""原始记录基础信息审核分组汇聚节点（仅等待，不产生数据）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import OriginBasicCollectorInput, OriginBasicCollectorOutput


def origin_basic_collector_node(
    state: OriginBasicCollectorInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OriginBasicCollectorOutput:
    """
    title: 原始记录基础信息审核汇聚
    desc: 等待「原始记录基础信息审核」分组下全部子维度审核完成（当前为原始记录内容格式审核），仅做透传等待并写入完成标记，不产生或修改任何审核数据
    """
    return OriginBasicCollectorOutput()

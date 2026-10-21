"""报告基础信息审核分组汇聚节点（仅等待，不产生数据）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RptBasicCollectorInput, RptBasicCollectorOutput


def rpt_basic_collector_node(
    state: RptBasicCollectorInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptBasicCollectorOutput:
    """
    title: 报告基础信息审核汇聚
    desc: 等待「报告基础信息审核」分组下 3 个子维度审核（报告封面内容审核、报告文档内容格式审核、报告上下文一致性审核）全部完成后汇聚，仅做透传等待并写入完成标记，不产生或修改任何审核数据
    """
    return RptBasicCollectorOutput()

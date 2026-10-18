from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import ComplianceCollectorInput, ComplianceCollectorOutput


def compliance_collector_node(
    state: ComplianceCollectorInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ComplianceCollectorOutput:
    """
    title: 合规性审核分组汇聚
    desc: 等待合规性审核分组下的编码规则审核/仪器设备审核/标准规范审核 3 个子维度审核全部完成后汇聚，仅做透传等待，不产生或修改任何数据
    """
    return ComplianceCollectorOutput()

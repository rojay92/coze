from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import QualificationCollectorInput, QualificationCollectorOutput


def qualification_collector_node(
    state: QualificationCollectorInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> QualificationCollectorOutput:
    """
    title: 资质审核分组汇聚
    desc: 等待资质审核分组下的资质审核子维度完成后汇聚，仅做透传等待，不产生或修改任何数据
    """
    return QualificationCollectorOutput()

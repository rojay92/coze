"""源数据提取节点：透传，作为统一入口并行分发到报告侧与原始记录侧"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import SourceDataExtractInput, SourceDataExtractOutput


def source_data_extract_node(
    state: SourceDataExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> SourceDataExtractOutput:
    """
    title: 源数据提取
    desc: 统一入口透传节点，将报告数据提取与原始记录数据提取作为两条并列分支并行启动；入参声明仅用于画布展示业务字段，节点内部不做加工
    """
    return SourceDataExtractOutput(
        sourceDataExtractDone="done",
    )

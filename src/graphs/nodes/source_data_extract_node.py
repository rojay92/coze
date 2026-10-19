"""源数据提取节点（透传）：入参校验通过后统一入口，并行分发到报告侧与原始记录侧"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import SourceDataExtractInput, SourceDataExtractOutput


def source_data_extract_node(
    state: SourceDataExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> SourceDataExtractOutput:
    """
    title: 源数据提取
    desc: 入参校验通过后的统一入口透传节点，不做任何聚合加工，仅写完成标记。作用是把条件边通过后的流程转换为正方形 task 节点，再由本节点并行分出「报告数据提取」与「原始记录数据提取」两条并列分支。
    """
    return SourceDataExtractOutput(sourceDataExtractDone="done")

"""原始记录细项抽取汇聚节点（透传）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordExtractGroupInput, RecordExtractGroupOutput


def record_extract_group_node(
    state: RecordExtractGroupInput, config: RunnableConfig, runtime: Runtime[Context]
) -> RecordExtractGroupOutput:
    """
    title: 原始记录细项抽取汇聚
    desc: 原始记录三个并行细项抽取（仪器清单/实验数据/基础数据）之后的透传汇聚节点，不做任何聚合加工，仅写完成标记。作用是把同一父节点的并行子节点用一条汇聚边收拢，再与报告分支一起进入委托单获取节点。
    """
    return RecordExtractGroupOutput(recordExtractDone="done")

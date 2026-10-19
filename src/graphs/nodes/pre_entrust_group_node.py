"""抽取侧总汇聚节点（透传）：报告侧抽取汇聚 + 原始记录侧抽取汇聚 → 单线指向委托单获取"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import PreEntrustGroupInput, PreEntrustGroupOutput


def pre_entrust_group_node(
    state: PreEntrustGroupInput, config: RunnableConfig, runtime: Runtime[Context]
) -> PreEntrustGroupOutput:
    """
    title: 抽取侧总汇聚
    desc: 报告侧抽取汇聚与原始记录侧抽取汇聚之后的总汇聚透传节点，不做任何聚合加工，仅写完成标记。作用是让两侧抽取结果在画布上呈现为单线指向委托单获取节点。
    """
    return PreEntrustGroupOutput(preEntrustGroupDone="done")

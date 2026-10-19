"""报告侧抽取汇聚节点（透传）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import ReportExtractGroupInput, ReportExtractGroupOutput


def report_extract_group_node(
    state: ReportExtractGroupInput, config: RunnableConfig, runtime: Runtime[Context]
) -> ReportExtractGroupOutput:
    """
    title: 报告侧抽取汇聚
    desc: 报告侧两个并行分支（报告编号抽取 / 报告基础数据抽取）之后的透传汇聚节点，不做任何聚合加工，仅写完成标记。作用是把同一父节点（报告数据提取）的并行子节点用一条汇聚边收拢，再与原始记录侧汇聚节点一起进入委托单获取节点。
    """
    return ReportExtractGroupOutput(reportExtractGroupDone="done")

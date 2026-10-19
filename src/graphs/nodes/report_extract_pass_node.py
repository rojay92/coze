"""报告结构化抽取分支的透传节点。

报告抽取（structured_extract）与原始记录抽取（aux_structured_extract → equipment_extract）
改为并行后，为保证两条并行分支节点数一致（平台 DAG 校验要求），在报告分支末尾放置本节点，
最终在委托单获取（entrust_fetch）节点上方汇合。
"""

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ReportExtractPassInput, ReportExtractPassOutput


def report_extract_pass_node(
    state: ReportExtractPassInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ReportExtractPassOutput:
    """
    title: 报告抽取完成透传
    desc: 报告结构化抽取分支的透传节点，不做任何数据加工，仅写入完成标记。作用是使「报告抽取」分支与「原始记录抽取→仪器清单抽取」分支节点数一致（平台 DAG 校验要求），并与仪器清单抽取节点一起在委托单获取节点上方汇合。
    """
    return ReportExtractPassOutput(reportExtractDone="done")

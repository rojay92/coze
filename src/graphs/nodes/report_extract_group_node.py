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
    desc: 报告侧两个并行分支（报告编号抽取 / 报告基础数据抽取）之后的透传汇聚节点，不做任何聚合加工。作用是把同一父节点（报告数据提取）的并行子节点用一条汇聚边收拢，再与原始记录侧汇聚节点一起进入委托单获取节点。入参仅用于画布展示，仅保留报告侧核心抽取结果（lyName/hasCover/testName/reportfiles/checkDate/reportText/reportId/reportNo/reportData），其余原始记录侧、LIMS、入参校验、入库、委托单及审核结果类变量均已剔除。
    """
    return ReportExtractGroupOutput(ok=True)

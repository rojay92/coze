"""报告/原始记录分支分发节点：编号唯一时统一扇出报告侧与原始记录侧三路抽取。"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ReportBranchEntryInput, ReportBranchEntryOutput


def report_branch_entry_node(
    state: ReportBranchEntryInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ReportBranchEntryOutput:
    """
    title: 报告/原始记录分支分发
    desc: 报告编号唯一时，将报告基础数据抽取、报告封面抽取、原始记录数据提取三路并行启动；报告编号冲突时本节点不执行
    """
    _ = state
    _ = config
    _ = runtime
    return ReportBranchEntryOutput(branchEntryDone="done")

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, JoinComplianceInput


def join_compliance_node(
    state: JoinComplianceInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 合规性结果汇聚
    desc: 真汇聚节点：等待编码规则/仪器设备/标准规范三项结果齐全后输出，防止重复执行
    """
    return StagePassOutput(stage="join_compliance")

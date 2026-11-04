"""
    title: 合规性维度分发
    desc: 扇出编码规则/仪器设备/标准规范三支，纯透传不产生数据
    """
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageComplianceSplitInput


def stage_compliance_split_node(state: StageComplianceSplitInput, config: RunnableConfig, runtime: Runtime[Context]) -> StagePassOutput:
    """
    title: 合规性审核分组
    desc: 透传节点，用于画布分组展示，子维度审核（编码/仪器/标准）作为分支挂在下方，结果直接汇聚到汇总节点
    """
    return StagePassOutput(stage="stage_compliance_split")

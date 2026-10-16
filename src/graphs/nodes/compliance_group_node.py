"""合规性审核分组透传节点（子维度审核结果直接汇聚到汇总节点）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import ComplianceGroupInput, ComplianceGroupOutput


def compliance_group_node(state: ComplianceGroupInput, config: RunnableConfig, runtime: Runtime[Context]) -> ComplianceGroupOutput:
    """
    title: 合规性审核分组
    desc: 透传节点，用于画布分组展示，子维度审核（编码/仪器/标准）作为分支挂在下方，结果直接汇聚到汇总节点
    """
    return ComplianceGroupOutput()

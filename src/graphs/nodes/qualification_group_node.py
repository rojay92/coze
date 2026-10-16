"""资质审核分组透传节点（子维度审核结果直接汇聚到汇总节点）"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import QualificationGroupInput, QualificationGroupOutput


def qualification_group_node(state: QualificationGroupInput, config: RunnableConfig, runtime: Runtime[Context]) -> QualificationGroupOutput:
    """
    title: 资质审核分组
    desc: 透传节点，用于画布分组展示，子维度审核（项目与参数资质范围）作为分支挂在下方，结果直接汇聚到汇总节点
    """
    return QualificationGroupOutput()

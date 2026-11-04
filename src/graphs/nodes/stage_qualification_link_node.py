"""
    title: 资质审核阶段占位
    desc: 单线阶段占位：串联资质审核取数链路，纯透传不产生数据
    """
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageQualificationLinkInput


def stage_qualification_link_node(state: StageQualificationLinkInput, config: RunnableConfig, runtime: Runtime[Context]) -> StagePassOutput:
    """
    title: 资质审核分组
    desc: 透传节点，用于画布分组展示，子维度审核（项目与参数资质范围）作为分支挂在下方，结果直接汇聚到汇总节点
    """
    return StagePassOutput(stage="stage_qualification_link")

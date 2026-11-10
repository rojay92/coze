"""
    title: 委托单样品信息一致性审核
    desc: 委托单样品信息一致性审核（原「委托单审核结果透传」）：委托单基础信息一致性审核结果（entrustAudit）经本节点原样透传给下游汇聚与汇总，不加工不修改
"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StagePassOutput, StageMultiEntrustSyncInput


def stage_multi_entrust_sync_node(
    state: StageMultiEntrustSyncInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 委托单样品信息一致性审核
    desc: 位于「委托单基础信息一致性审核」之后、多源分组汇聚之前的透传节点（原名「委托单审核结果透传」）：委托单基础信息一致性审核结果（entrustAudit）不经本节点加工，由全局状态原样透传给 join_multi / summary_audit；本节点不读取也不修改任何审核数据，仅作等待汇聚使用（使委托单分支末尾不是 stage_multi_split 的直接子节点，满足平台并行汇聚校验）
    """
    return StagePassOutput(stage="stage_multi_entrust_sync")

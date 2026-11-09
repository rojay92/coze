"""多源数据审核分组 - 报告结果一致性审核结果透传节点

用途：在多源数据审核分组内，`rpt_data_audit` 分支（深度 2）与其它分支的末端节点（深度 3）
必须处于同一层级才能被同一个 list 汇聚边收拢；本节点作为该分支的深度 3 末端，只做透传。
"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StageMultiDataSyncInput, StagePassOutput


def stage_multi_data_sync_node(
    state: StageMultiDataSyncInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 报告结果一致性审核结果透传
    desc: 多源数据审核分组内报告结果一致性审核分支的末端透传节点，不消费也不修改任何数据，仅用于与同组其它分支末端一起被汇聚边统一收拢
    """
    ctx = runtime.context
    return StagePassOutput()

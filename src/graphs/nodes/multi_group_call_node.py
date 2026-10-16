"""分组调用节点：多源数据审核分组（调用多源数据审核分组子图）"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import MultiGroupGraphInput, MultiGroupGraphOutput
from graphs.multi_group_graph import multi_group_subgraph

logger = logging.getLogger(__name__)


def multi_group_call_node(state: MultiGroupGraphInput, config: RunnableConfig, runtime: Runtime[Context]) -> MultiGroupGraphOutput:
    """
    title: 多源数据审核分组
    desc: 调用「多源数据审核分组」子图，内部并行执行 文件完整性 / 委托单一致性 / 原始记录一致性 / 日期逻辑 四个子维度审核，再汇聚为「多源数据审核」分类汇总（含通过状态与问题清单）
    """
    _ = config
    result = multi_group_subgraph.invoke(
        {
            "entrustTexts": state.entrustTexts,
            "originTexts": state.originTexts,
            "lims_system_data": state.lims_system_data,
            "structured_data": state.structured_data,
            "entrust_structured_data": state.entrust_structured_data,
            "original_record_structured_data": state.original_record_structured_data,
        },
        context=runtime.context,
    )
    logger.info("多源数据审核分组子图执行完成")
    if isinstance(result, MultiGroupGraphOutput):
        return result
    value = result.get("multi_group_result", {}) if isinstance(result, dict) else {}
    return MultiGroupGraphOutput(multi_group_result=value if isinstance(value, dict) else {})

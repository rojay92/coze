"""分组调用节点：基础信息审核分组（调用基础信息审核分组子图）"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import BasicGroupGraphInput, BasicGroupGraphOutput
from graphs.basic_group_graph import basic_group_subgraph

logger = logging.getLogger(__name__)


def basic_group_call_node(state: BasicGroupGraphInput, config: RunnableConfig, runtime: Runtime[Context]) -> BasicGroupGraphOutput:
    """
    title: 基础信息审核分组
    desc: 调用「基础信息审核分组」子图，内部并行执行 封面内容 / 文档格式 / 错别字与语言逻辑 / 关键信息一致性 四个子维度审核，再汇聚为「基础信息审核」分类汇总（含通过状态与问题清单）
    """
    _ = config
    result = basic_group_subgraph.invoke(
        {
            "reportText": state.reportText,
            "reportLibrary": state.reportLibrary,
            "structured_data": state.structured_data,
            "lims_system_data": state.lims_system_data,
            "reportNo": state.reportNo,
        },
        context=runtime.context,
    )
    logger.info("基础信息审核分组子图执行完成")
    if isinstance(result, BasicGroupGraphOutput):
        return result
    value = result.get("basic_group_result", {}) if isinstance(result, dict) else {}
    return BasicGroupGraphOutput(basic_group_result=value if isinstance(value, dict) else {})

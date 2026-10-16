"""分组调用节点：资质审核分组（调用资质审核分组子图）"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import QualificationGroupGraphInput, QualificationGroupGraphOutput
from graphs.qualification_group_graph import qualification_group_subgraph

logger = logging.getLogger(__name__)


def qualification_group_call_node(state: QualificationGroupGraphInput, config: RunnableConfig, runtime: Runtime[Context]) -> QualificationGroupGraphOutput:
    """
    title: 资质审核分组
    desc: 调用「资质审核分组」子图，执行 检测项目与参数资质范围 审核，再汇聚为「资质审核」分类汇总（含通过状态与问题清单）
    """
    _ = config
    result = qualification_group_subgraph.invoke(
        {
            "reportText": state.reportText,
            "entrustTexts": state.entrustTexts,
            "lims_system_data": state.lims_system_data,
            "structured_data": state.structured_data,
            "entrust_structured_data": state.entrust_structured_data,
        },
        context=runtime.context,
    )
    logger.info("资质审核分组子图执行完成")
    if isinstance(result, QualificationGroupGraphOutput):
        return result
    value = result.get("qualification_group_result", {}) if isinstance(result, dict) else {}
    return QualificationGroupGraphOutput(qualification_group_result=value if isinstance(value, dict) else {})

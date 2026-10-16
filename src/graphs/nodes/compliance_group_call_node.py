"""分组调用节点：合规性审核分组（调用合规性审核分组子图）"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ComplianceGroupGraphInput, ComplianceGroupGraphOutput
from graphs.compliance_group_graph import compliance_group_subgraph

logger = logging.getLogger(__name__)


def compliance_group_call_node(state: ComplianceGroupGraphInput, config: RunnableConfig, runtime: Runtime[Context]) -> ComplianceGroupGraphOutput:
    """
    title: 合规性审核分组
    desc: 调用「合规性审核分组」子图，内部三条等长（各2节点）并行分支：编码规则获取→编码审核 / LIMS仪器取数→仪器审核 / LIMS标准取数→标准审核，再汇聚为「合规性审核」分类汇总（含通过状态与问题清单）
    """
    _ = config
    result = compliance_group_subgraph.invoke(
        {
            "reportText": state.reportText,
            "originTexts": state.originTexts,
            "structured_data": state.structured_data,
            "original_record_structured_data": state.original_record_structured_data,
            "reportNo": state.reportNo,
            "lyName": state.lyName,
            "entrustNo": state.entrustNo,
            "taskNo": state.taskNo,
            "sampleNo": state.sampleNo,
        },
        context=runtime.context,
    )
    logger.info("合规性审核分组子图执行完成")
    if isinstance(result, ComplianceGroupGraphOutput):
        return result
    value = result.get("compliance_group_result", {}) if isinstance(result, dict) else {}
    return ComplianceGroupGraphOutput(compliance_group_result=value if isinstance(value, dict) else {})

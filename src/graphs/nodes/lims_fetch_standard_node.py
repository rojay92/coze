"""LIMS 标准数据获取节点：在标准规范审核前，用报告编号从 LIMS 获取标准规范数据"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsFetchStandardInput, LimsFetchStandardOutput
from graphs.nodes._lims_system_helper import fetch_standards

logger = logging.getLogger(__name__)


def lims_fetch_standard_node(
    state: LimsFetchStandardInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsFetchStandardOutput:
    """
    title: LIMS标准数据获取
    desc: 在标准规范审核前，用编号抽取得到的报告编号调用 LIMS 系统接口获取标准规范数据（现行/废止/替代状态等），供标准规范审核使用
    integrations: Coze工作流
    """
    ctx = runtime.context
    _ = ctx
    _ = config

    report_no = state.reportNo or ""
    if report_no:
        logger.info(f"LIMS 标准数据获取，报告编号: {report_no}")
    else:
        logger.warning("reportNo 为空，LIMS 标准数据获取将缺少报告编号查询条件")

    standards = fetch_standards(report_no or None)
    return LimsFetchStandardOutput(limsStandardData={"standards": standards})

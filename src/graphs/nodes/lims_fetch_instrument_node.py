"""LIMS 仪器数据获取节点：在仪器设备审核前，用报告编号从 LIMS 获取仪器设备数据"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsFetchInstrumentInput, LimsFetchInstrumentOutput
from graphs.nodes._lims_system_helper import fetch_instruments

logger = logging.getLogger(__name__)


def lims_fetch_instrument_node(
    state: LimsFetchInstrumentInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsFetchInstrumentOutput:
    """
    title: LIMS仪器数据获取
    desc: 在仪器设备审核前，用编号抽取得到的报告编号调用 LIMS 系统接口获取仪器设备数据（检定有效期、适用范围等），供仪器设备审核使用
    integrations: Coze工作流
    """
    ctx = runtime.context
    _ = ctx
    _ = config

    report_no = state.reportNo or ""
    if report_no:
        logger.info(f"LIMS 仪器数据获取，报告编号: {report_no}")
    else:
        logger.warning("reportNo 为空，LIMS 仪器数据获取将缺少报告编号查询条件")

    instruments = fetch_instruments(report_no or None)
    return LimsFetchInstrumentOutput(limsInstrumentData={"equipment": instruments})

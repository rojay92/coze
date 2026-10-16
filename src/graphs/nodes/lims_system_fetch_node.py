"""LIMS 系统数据获取节点：从 LIMS 系统获取人员、仪器、标准、编码规则、资质范围等数据

依赖编号抽取节点输出的报告编号（LIMS 按报告编号查询关联数据），编排上位于统一数据库入库（db_store）之前，
与委托单/原始记录结构化抽取、编码规则获取并行执行
"""
import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsSystemFetchInput, LimsSystemFetchOutput
from graphs.nodes._lims_system_helper import fetch_all_lims_data

logger = logging.getLogger(__name__)


def _first_number_value(number_data: Any, key: str = "报告编号") -> str:
    """从编号抽取结果中取指定类型的第一个非空编号值"""
    if not isinstance(number_data, dict):
        return ""
    items = number_data.get(key)
    if not isinstance(items, list):
        return ""
    for item in items:
        if isinstance(item, dict):
            value = str(item.get("value", "") or "").strip()
            if value:
                return value
        elif isinstance(item, str) and item.strip():
            return item.strip()
    return ""


def lims_system_fetch_node(
    state: LimsSystemFetchInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsSystemFetchOutput:
    """
    title: LIMS系统数据获取
    desc: 用编号抽取得到的报告编号调用 LIMS 系统接口，获取审核所需的数据（人员、仪器、标准、编码规则、资质范围）
    integrations: Coze工作流
    """
    ctx = runtime.context
    _ = ctx

    report_no = _first_number_value(state.number_data, "报告编号")
    if report_no:
        logger.info(f"LIMS 系统数据获取，报告编号: {report_no}")
    else:
        logger.warning("编号抽取结果中无报告编号，LIMS 系统数据获取将缺少报告编号查询条件")

    data = fetch_all_lims_data(report_no or None)
    return LimsSystemFetchOutput(lims_system_data=data)

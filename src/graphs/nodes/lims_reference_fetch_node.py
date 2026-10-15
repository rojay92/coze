"""LIMS 参考数据获取节点：从 LIMS 系统获取人员、仪器、标准、编码规则、资质范围等参考数据

依赖编号抽取节点输出的报告编号（LIMS 按报告编号查询关联参考数据），因此编排上位于 number_extract 之后
"""
import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsReferenceFetchInput, LimsReferenceFetchOutput
from graphs.nodes._lims_reference_helper import fetch_all_reference_data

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


def lims_reference_fetch_node(
    state: LimsReferenceFetchInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsReferenceFetchOutput:
    """
    title: LIMS参考数据获取
    desc: 用编号抽取得到的报告编号调用 LIMS 系统接口，获取审核所需的参考数据（人员、仪器、标准、编码规则、资质范围）
    integrations: Coze工作流
    """
    ctx = runtime.context
    _ = ctx

    report_no = _first_number_value(state.number_data, "报告编号")
    if report_no:
        logger.info(f"LIMS 参考数据获取，报告编号: {report_no}")
    else:
        logger.warning("编号抽取结果中无报告编号，LIMS 参考数据获取将缺少报告编号查询条件")

    data = fetch_all_reference_data(report_no or None)
    return LimsReferenceFetchOutput(lims_reference_data=data)

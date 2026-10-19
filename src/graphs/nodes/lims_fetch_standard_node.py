"""标准数据获取(LIMS)节点：在标准规范审核前，用检测日期与标准编号列表从 LIMS 获取标准规范数据"""
import logging
from typing import List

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
    title: 标准数据获取(LIMS)
    desc: 在标准规范审核前，用原始记录侧抽取汇聚映射的检测日期(checkDate)与标准编号列表(standardCodes)调用 LIMS 系统接口获取标准规范数据（现行/废止/替代状态等），供标准规范审核使用。两者皆空时直接跳过不发起调用。
    integrations: Coze工作流
    """
    ctx = runtime.context
    _ = ctx
    _ = config

    check_date = state.checkDate or ""
    std_codes: List[str] = state.standardCodes or []

    if not check_date and not std_codes:
        logger.warning("检测日期与标准编号皆为空，标准数据获取(LIMS)已跳过")
        return LimsFetchStandardOutput(limsStandardData={"standards": []})

    logger.info(f"标准数据获取(LIMS)，检测日期: {check_date}, 标准数: {len(std_codes)}")
    standards = fetch_standards(check_date, std_codes)
    return LimsFetchStandardOutput(limsStandardData={"standards": standards})

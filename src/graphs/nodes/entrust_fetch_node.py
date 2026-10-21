"""委托单获取节点：调用 LIMS 接口(type=10)按报告编号获取委托单结构化数据"""
import logging
from typing import Any, Dict

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import EntrustFetchInput, EntrustFetchOutput
from graphs.nodes._lims_system_helper import fetch_entrust

logger = logging.getLogger(__name__)

# LIMS 委托单返回的中文 key → 内部英文驼峰 key 映射
_LIMS_TO_EN: Dict[str, str] = {
    "委托编号": "entrustNo",
    "工程名称": "projectName",
    "委托单位": "entrustUnit",
    "检测机构": "testUnit",
    "参建单位": "constructionUnits",
    "检测项目": "archivesName",
    "检测依据": "detectionStandards",
    "检测参数": "testParams",
    "委托日期": "entrustDate",
}


def _to_english_keys(structured: Dict[str, Any]) -> Dict[str, Any]:
    """将 LIMS 返回的中文 key 映射为内部英文驼峰 key；未知 key 原样保留"""
    result: Dict[str, Any] = {}
    for k, v in structured.items():
        result[_LIMS_TO_EN.get(k, k)] = v
    return result


def entrust_fetch_node(state: EntrustFetchInput, config: RunnableConfig, runtime: Runtime[Context]) -> EntrustFetchOutput:
    """
    title: 委托单获取(LIMS)
    desc: 调用 LIMS 系统接口(type=10)按报告编号获取委托单结构化数据，供多源数据审核子维度使用
    integrations: LIMS系统数据获取
    """
    _ = config
    _ = runtime.context

    report_no: str = state.reportNo or ""
    raw: Dict[str, Any] = fetch_entrust(report_no or None)
    if not isinstance(raw, dict):
        raw = {}
    if not raw:
        logger.warning("委托单获取(LIMS)未返回结构化数据，reportNo=%s", report_no)

    structured: Dict[str, Any] = _to_english_keys(raw)
    return EntrustFetchOutput(entrustData=structured)

"""委托单获取节点：调用 LIMS 接口(type=10)按报告编号获取委托单结构化数据"""
import logging
from typing import Any, Dict, List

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

# 英文 key → 中文展示标签（仅用于拼装可读文本）
_EN_LABEL: Dict[str, str] = {v: k for k, v in _LIMS_TO_EN.items()}

# 拼装文本时优先呈现的字段顺序（与多源数据审核子维度读取对齐）
_TEXT_KEY_ORDER: List[str] = [
    "entrustNo",
    "projectName",
    "entrustUnit",
    "testUnit",
    "constructionUnits",
    "archivesName",
    "detectionStandards",
    "testParams",
    "entrustDate",
]


def _to_english_keys(structured: Dict[str, Any]) -> Dict[str, Any]:
    """将 LIMS 返回的中文 key 映射为内部英文驼峰 key；未知 key 原样保留"""
    result: Dict[str, Any] = {}
    for k, v in structured.items():
        result[_LIMS_TO_EN.get(k, k)] = v
    return result


def _to_text(value: Any) -> str:
    """将任意结构化的值转换为可读文本"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        parts: List[str] = [_to_text(item) for item in value]
        return "、".join([p for p in parts if p])
    if isinstance(value, dict):
        parts2: List[str] = []
        for k, v in value.items():
            text = _to_text(v)
            if text:
                parts2.append(f"{k}:{text}")
        return "；".join(parts2)
    return str(value).strip()


def _render_entrust_text(structured: Dict[str, Any]) -> List[str]:
    """把委托单结构化数据拼装成可读文本，供完整性/一致性审核判断委托单是否存在"""
    if not structured:
        return []
    lines: List[str] = []
    for key in _TEXT_KEY_ORDER:
        if key not in structured:
            continue
        text = _to_text(structured.get(key))
        if text:
            lines.append(f"{_EN_LABEL.get(key, key)}：{text}")
    if not lines:
        for key, value in structured.items():
            text = _to_text(value)
            if text:
                lines.append(f"{_EN_LABEL.get(key, key)}：{text}")
    return ["\n".join(lines)] if lines else []


def entrust_fetch_node(state: EntrustFetchInput, config: RunnableConfig, runtime: Runtime[Context]) -> EntrustFetchOutput:
    """
    title: 委托单获取(LIMS)
    desc: 调用 LIMS 系统接口(type=10)按报告编号获取委托单结构化数据，并拼装可读文本供多源数据审核子维度使用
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
    entrust_texts: List[str] = _render_entrust_text(structured)
    return EntrustFetchOutput(entrustStructuredData=structured, entrustTexts=entrust_texts)

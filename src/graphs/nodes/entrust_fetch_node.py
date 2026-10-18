"""委托单获取节点：调用 LIMS 接口(type=10)按报告编号获取委托单结构化数据"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import EntrustFetchInput, EntrustFetchOutput
from graphs.nodes._lims_system_helper import fetch_entrust

logger = logging.getLogger(__name__)

# 拼装文本时优先呈现的字段顺序（与多源数据审核子维度读取对齐）
_TEXT_KEY_ORDER: List[str] = [
    "委托编号",
    "工程名称",
    "委托单位",
    "检测机构",
    "参建单位",
    "检测项目",
    "检测依据",
    "检测参数",
    "委托日期",
]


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
            lines.append(f"{key}：{text}")
    if not lines:
        for key, value in structured.items():
            text = _to_text(value)
            if text:
                lines.append(f"{key}：{text}")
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
    structured: Dict[str, Any] = fetch_entrust(report_no or None)
    if not isinstance(structured, dict):
        structured = {}
    if not structured:
        logger.warning("委托单获取(LIMS)未返回结构化数据，reportNo=%s", report_no)

    entrust_texts: List[str] = _render_entrust_text(structured)
    return EntrustFetchOutput(entrust_structured_data=structured, entrustTexts=entrust_texts)

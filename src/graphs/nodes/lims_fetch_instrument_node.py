"""仪器获取(LIMS)节点：按原始记录检测日期与仪器编号从 LIMS 获取仪器设备数据"""
import re
import logging
from typing import Any, Dict, List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsFetchInstrumentInput, LimsFetchInstrumentOutput
from graphs.nodes._lims_system_helper import fetch_instruments

logger = logging.getLogger(__name__)


def _normalize_date(raw: Any) -> str:
    """将原始记录中的检测日期规范化为 YYYY-MM-DD；无法解析时原样返回。"""
    if raw is None:
        return ""
    text: str = str(raw).strip()
    if not text:
        return ""
    match = re.search(r"(\d{4})\D{0,3}(\d{1,2})\D{0,3}(\d{1,2})", text)
    if match:
        year: str = match.group(1)
        month: int = int(match.group(2))
        day: int = int(match.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year}-{month:02d}-{day:02d}"
    compact = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", text)
    if compact:
        return f"{compact.group(1)}-{compact.group(2)}-{compact.group(3)}"
    return text


def _extract_equipment_codes(osd: Dict[str, Any]) -> List[str]:
    """从原始记录 equipment 列表中提取非空仪器编号。"""
    items: Any = osd.get("equipment")
    codes: List[str] = []
    if not isinstance(items, list):
        return codes
    for item in items:
        if not isinstance(item, dict):
            continue
        code: Any = item.get("equipmentNo")
        if code is None:
            code = item.get("no")
        if code is None:
            continue
        code_str: str = str(code).strip()
        if code_str:
            codes.append(code_str)
    return codes


def lims_fetch_instrument_node(
    state: LimsFetchInstrumentInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsFetchInstrumentOutput:
    """
    title: 仪器获取(LIMS)
    desc: 从原始记录结构化数据中取检测日期与仪器编号列表，映射为 {checkDate, equipmentCodes} 调用 LIMS 获取仪器设备数据（检定有效期、适用范围等），供仪器设备审核使用
    integrations: Coze工作流
    """
    ctx = runtime.context
    _ = ctx
    _ = config

    osd: Dict[str, Any] = state.originalRecordStructuredData or {}
    check_date: str = _normalize_date(osd.get("testDate"))
    equipment_codes: List[str] = _extract_equipment_codes(osd)

    logger.info(f"仪器获取(LIMS)，检测日期: {check_date}, 仪器编号: {equipment_codes}")

    instruments = fetch_instruments(check_date=check_date, equipment_codes=equipment_codes)
    return LimsFetchInstrumentOutput(limsInstrumentData={"equipment": instruments})

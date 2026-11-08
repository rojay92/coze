"""报告仪器数据组装节点：从报告结构化数据中组装 LIMS 仪器台账查询入参（检测日期 + 仪器编号）"""
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import RptInstrumentAssembleInput, RptInstrumentAssembleOutput
from graphs.nodes._equipment_extract_helper import merge_equipment, to_equipment_codes

logger = logging.getLogger(__name__)

_DATE_PATTERN = re.compile(r"(\d{4})\D{0,2}(\d{1,2})\D{0,2}(\d{1,2})")


def _normalize_check_date(raw: Any) -> str:
    """检测日期归一为 YYYY-MM-DD（时间戳/中文日期/斜杠日期均可），解析不出返回空串"""
    if raw is None:
        return ""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
        if value > 1e12:
            value = value / 1000.0
        if value > 1e9:
            return datetime.fromtimestamp(value).strftime("%Y-%m-%d")
        return ""
    text: str = raw if isinstance(raw, str) else str(raw)
    text = text.strip()
    if not text:
        return ""
    matched: Optional[re.Match[str]] = _DATE_PATTERN.search(text)
    if matched is None:
        return ""
    year: int = int(matched.group(1))
    month: int = int(matched.group(2))
    day: int = int(matched.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return ""
    return f"{year:04d}-{month:02d}-{day:02d}"


def _report_equipment_items(report_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """取报告结构化数据中的仪器清单（仅保留 dict 项）"""
    raw_items: Any = report_data.get("equipment")
    if not isinstance(raw_items, list):
        return []
    items: List[Dict[str, Any]] = []
    for item in raw_items:
        if isinstance(item, dict):
            items.append(item)
    return items


def rpt_instrument_assemble_node(
    state: RptInstrumentAssembleInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptInstrumentAssembleOutput:
    """
    title: 报告仪器数据组装
    desc: 从报告结构化数据（reportData）中组装 LIMS 仪器台账查询入参：checkDate 取报告 testDate 归一为 YYYY-MM-DD（解析不出为空串）；equipmentCodes 取报告仪器清单中的仪器编号（兼容 no/equipmentNo/instrument_id，按出现顺序去重，无编号项忽略）。本节点不调用大模型、不访问 LIMS，仅做纯数据组装；checkDate 与并行的「报告标准数据组装」同源同规则，全局状态该字段声明了非空优先 reducer，并行写入不冲突。
    """
    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    check_date: str = _normalize_check_date(report_data.get("testDate"))
    merged_equipment: List[Dict[str, str]] = merge_equipment([], _report_equipment_items(report_data))
    equipment_codes: List[str] = to_equipment_codes(merged_equipment)

    logger.info(f"报告仪器数据组装，检测日期: {check_date}, 仪器编号({len(equipment_codes)}): {equipment_codes}")

    return RptInstrumentAssembleOutput(checkDate=check_date, equipmentCodes=equipment_codes)

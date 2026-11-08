"""报告仪器数据组装节点：从报告结构化数据中组装 LIMS 仪器台账查询入参（检测日期 + 仪器编号）"""
import logging
import re
import unicodedata
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import RptInstrumentAssembleInput, RptInstrumentAssembleOutput
from graphs.nodes._equipment_extract_helper import merge_equipment, to_equipment_codes

logger = logging.getLogger(__name__)

# 兼容 2023-07-15 / 2023/7/15 / 2023.07.15 / 2023年7月15日 等写法
_DATE_PATTERN = re.compile(r"(\d{4})\D{0,2}(\d{1,2})\D{0,2}(\d{1,2})")


def _normalize_check_date(raw: Any) -> str:
    """把报告中的检测日期归一为 YYYY-MM-DD，无法解析时返回空串"""
    if raw is None:
        return ""
    text: str = unicodedata.normalize("NFKC", str(raw)).strip()
    if not text:
        return ""
    match = _DATE_PATTERN.search(text)
    if match is None:
        return ""
    year_text, month_text, day_text = match.group(1), match.group(2), match.group(3)
    month = int(month_text)
    day = int(day_text)
    if month < 1 or month > 12 or day < 1 or day > 31:
        return ""
    return f"{int(year_text):04d}-{month:02d}-{day:02d}"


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
    desc: 从报告结构化数据（reportData）中组装 LIMS 仪器台账查询入参：checkDate 取报告检测日期 testDate（归一为 YYYY-MM-DD，无法解析时为空串），equipmentCodes 取报告仪器清单中的仪器编号（兼容 no/equipmentNo/instrument_id，按出现顺序去重，无编号项忽略）。本节点不调用大模型、不访问 LIMS，仅做纯数据组装。
    """
    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    check_date: str = _normalize_check_date(report_data.get("testDate"))
    merged_equipment: List[Dict[str, str]] = merge_equipment([], _report_equipment_items(report_data))
    equipment_codes: List[str] = to_equipment_codes(merged_equipment)

    logger.info(f"报告仪器数据组装，检测日期: {check_date}, 仪器编号({len(equipment_codes)}): {equipment_codes}")

    return RptInstrumentAssembleOutput(checkDate=check_date, equipmentCodes=equipment_codes)

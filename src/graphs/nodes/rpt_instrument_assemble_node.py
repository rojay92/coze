"""报告仪器数据组装节点：从报告结构化数据中组装 LIMS 仪器台账查询入参（检测日期 + 仪器编号）"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import RptInstrumentAssembleInput, RptInstrumentAssembleOutput
from graphs.nodes._audit_utils import pick_check_date
from graphs.nodes._equipment_extract_helper import merge_equipment, to_equipment_codes, to_equipment_list

logger = logging.getLogger(__name__)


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
    desc: 从报告结构化数据（reportData）中组装 LIMS 仪器台账查询入参：checkDate 取报告检测日期（取值链 detectionDate 检测日期 → detectionStartDate 检测开始日期 → testDate 试验日期，归一为 YYYY-MM-DD，解析不出为空串）；equipmentCodes 取报告仪器清单中的仪器编号（兼容 no/equipmentNo/instrument_id，按出现顺序去重，无编号项忽略）；equipmentList 同时保留每台仪器的编号与名称（[{name,no}]，有编号项按编号去重保序，无编号项按名称去重后保留、no 为空串），供仪器获取(LIMS)节点做「报告侧名称优先、LIMS 台账名称兜底」的名称来源。本节点不调用大模型、不访问 LIMS，仅做纯数据组装；checkDate 与并行的「报告标准数据组装」同源同规则，全局状态该字段声明了非空优先 reducer，并行写入不冲突。
    """
    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    check_date: str = pick_check_date(report_data)
    merged_equipment: List[Dict[str, str]] = merge_equipment([], _report_equipment_items(report_data))
    equipment_codes: List[str] = to_equipment_codes(merged_equipment)
    equipment_items: List[Dict[str, str]] = to_equipment_list(merged_equipment)

    logger.info(
        f"报告仪器数据组装，检测日期: {check_date}, 仪器编号({len(equipment_codes)}): {equipment_codes}, "
        f"仪器清单明细: {[{'no': item.get('no', ''), 'name': item.get('name', '')} for item in equipment_items]}"
    )

    return RptInstrumentAssembleOutput(
        checkDate=check_date, equipmentCodes=equipment_codes, equipmentList=equipment_items
    )

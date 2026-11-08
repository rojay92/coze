"""报告仪器数据组装节点：从报告结构化数据中组装 LIMS 仪器台账查询入参（仪器编号）"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import RptInstrumentAssembleInput, RptInstrumentAssembleOutput
from graphs.nodes._equipment_extract_helper import merge_equipment, to_equipment_codes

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
    desc: 从报告结构化数据（reportData）中组装 LIMS 仪器台账查询入参：equipmentCodes 取报告仪器清单中的仪器编号（兼容 no/equipmentNo/instrument_id，按出现顺序去重，无编号项忽略）。本节点不调用大模型、不访问 LIMS，仅做纯数据组装。检测日期 checkDate 由并行的「报告标准数据组装」节点从同一份 reportData 统一产出（避免两个并行节点在同一 superstep 重复写 checkDate 触发 InvalidUpdateError），仪器获取(LIMS)读取该公共日期。
    """
    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    merged_equipment: List[Dict[str, str]] = merge_equipment([], _report_equipment_items(report_data))
    equipment_codes: List[str] = to_equipment_codes(merged_equipment)

    logger.info(f"报告仪器数据组装，仪器编号({len(equipment_codes)}): {equipment_codes}")

    return RptInstrumentAssembleOutput(equipmentCodes=equipment_codes)

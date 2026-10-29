"""仪器获取(LIMS)节点：按检测日期与仪器编号从 LIMS 获取仪器设备数据"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsFetchInstrumentInput, LimsFetchInstrumentOutput
from graphs.nodes._lims_system_helper import fetch_instruments_detail

logger = logging.getLogger(__name__)


def lims_fetch_instrument_node(
    state: LimsFetchInstrumentInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsFetchInstrumentOutput:
    """
    title: 仪器获取(LIMS)
    desc: 入参为 {checkDate, equipmentCodes}（由原始记录 testDate/仪器编号映射而来），据此调用 LIMS 工作流获取仪器设备数据（检定有效期、适用范围等），输出 limsEquipmentData 与取数状态 limsEquipmentStatus（ok/empty/error）；取不到台账时下游仪器设备审核不判超期、结论为待确认
    integrations: Coze工作流
    """
    ctx = runtime.context
    _ = ctx
    _ = config

    check_date: str = (state.checkDate or "").strip()
    equipment_codes: List[str] = [str(c).strip() for c in (state.equipmentCodes or []) if str(c).strip()]

    logger.info(f"仪器获取(LIMS)，检测日期: {check_date}, 仪器编号: {equipment_codes}")

    detail: Dict[str, Any] = fetch_instruments_detail(check_date=check_date, equipment_codes=equipment_codes)
    instruments: List[Any] = detail.get("data") if isinstance(detail.get("data"), list) else []
    status: Dict[str, Any] = {
        "status": str(detail.get("status") or "empty"),
        "message": str(detail.get("message") or ""),
    }
    return LimsFetchInstrumentOutput(
        limsEquipmentData={"equipment": instruments},
        limsEquipmentStatus=status,
    )

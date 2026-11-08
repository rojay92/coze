"""仪器获取(LIMS)节点：按检测日期与仪器编号从 LIMS 获取仪器设备数据"""
import json
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsFetchInstrumentInput, LimsFetchInstrumentOutput
from graphs.nodes._lims_system_helper import fetch_instruments_detail

logger = logging.getLogger(__name__)


def _build_payload(
    check_date: str,
    equipment_codes: List[str],
    instruments: List[Dict[str, Any]],
    lims_status: str,
    message: str,
) -> Dict[str, Any]:
    """把 LIMS 取数结果组装为 rptDevAudit（仅取数，不做超期/适配判定，状态固定为待确认）"""
    if lims_status == "error":
        summary = f"LIMS 仪器台账取数失败（{message or '网络异常或返回错误码'}），无法获取仪器检定信息，需人工确认"
    elif not instruments:
        summary = f"LIMS 未返回仪器台账数据（status={lims_status or 'empty'}{('，' + message) if message else ''}），需人工确认"
    else:
        date_text = check_date or "（空）"
        summary = (
            f"已按检测日期 {date_text} 与 {len(equipment_codes)} 个仪器编号获取 LIMS 仪器台账 {len(instruments)} 台；"
            "本节点仅取数，未执行超期与适配判定，需人工复核"
        )

    return {
        "label": "仪器有效性审核",
        "status": "待确认",
        "test_date": check_date,
        "equipment_codes": equipment_codes,
        "equipment": instruments,
        "instrument_review": [],
        "lims_status": lims_status or "empty",
        "reason": summary,
        "overall_summary": summary,
    }


def lims_fetch_instrument_node(
    state: LimsFetchInstrumentInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsFetchInstrumentOutput:
    """
    title: 仪器获取(LIMS)
    desc: 入参为 {checkDate, equipmentCodes}（由报告仪器数据组装节点产出），据此调用 LIMS 工作流获取仪器设备数据（检定有效期、适用范围等），并把取数结果组装为 rptDevAudit（含 LIMS 原始台账、取数状态与说明）。本节点只取数，不判超期、不判适配，status 固定为待确认。
    integrations: Coze工作流
    """
    check_date: str = (state.checkDate or "").strip()
    equipment_codes: List[str] = [str(c).strip() for c in (state.equipmentCodes or []) if str(c).strip()]

    logger.info(f"仪器获取(LIMS)，检测日期: {check_date}, 仪器编号: {equipment_codes}")

    detail: Dict[str, Any] = fetch_instruments_detail(check_date=check_date, equipment_codes=equipment_codes)
    raw_instruments: Any = detail.get("data")
    instruments: List[Dict[str, Any]] = []
    if isinstance(raw_instruments, list):
        for item in raw_instruments:
            if isinstance(item, dict):
                instruments.append(item)
    lims_status: str = str(detail.get("status") or "empty")
    message: str = str(detail.get("message") or "")

    payload: Dict[str, Any] = _build_payload(
        check_date=check_date,
        equipment_codes=equipment_codes,
        instruments=instruments,
        lims_status=lims_status,
        message=message,
    )
    logger.info(
        f"仪器获取(LIMS)完成，status={lims_status}, 台账{len(instruments)}台, 编号{len(equipment_codes)}个"
    )

    return LimsFetchInstrumentOutput(rptDevAudit=json.dumps(payload, ensure_ascii=False))

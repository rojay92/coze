"""标准数据获取(LIMS)节点：按检测日期与标准编号从 LIMS 获取标准台账，并组装为 rptStdAudit"""
import json
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsFetchStandardInput, LimsFetchStandardOutput
from graphs.nodes._lims_system_helper import fetch_standards_detail

logger = logging.getLogger(__name__)

_LABEL: str = "标准有效性审核"


def _build_payload(
    check_date: str,
    standard_codes: List[str],
    standards: List[Dict[str, Any]],
    lims_status: str,
    message: str,
) -> Dict[str, Any]:
    """把 LIMS 取数结果组装为 rptStdAudit（仅取数，不判现行/废止与适配，状态固定为待确认）"""
    if lims_status == "error":
        summary = f"LIMS 标准台账取数失败（{message or '网络异常或返回错误码'}），无法获取标准现行/废止状态，需人工确认"
    elif not standards:
        summary = f"LIMS 未返回标准台账数据（status={lims_status or 'empty'}{('，' + message) if message else ''}），需人工确认"
    else:
        date_text = check_date or "（空）"
        summary = (
            f"已按检测日期 {date_text} 与 {len(standard_codes)} 个标准编号获取 LIMS 标准台账 {len(standards)} 条；"
            "本节点仅取数，未判定标准现行/废止与适配性，需人工复核"
        )

    return {
        "label": _LABEL,
        "status": "待确认",
        "test_date": check_date,
        "standard_codes": standard_codes,
        "standards": standards,
        "standard_review": [],
        "lims_status": lims_status or "empty",
        "reason": summary,
        "overall_summary": summary,
    }


def lims_fetch_standard_node(
    state: LimsFetchStandardInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsFetchStandardOutput:
    """
    title: 标准数据获取(LIMS)
    desc: 入参为 {checkDate, standardCodes}（由报告标准数据组装节点产出），据此调用 LIMS 工作流获取标准台账数据（现行/废止/替代状态、适用范围等），并把取数结果组装为 rptStdAudit（含 LIMS 原始台账、取数状态与说明）。本节点只取数，不判标准现行/废止、不判适配性，status 固定为待确认；两者皆空时直接跳过不发起调用。
    integrations: Coze工作流
    """
    check_date: str = (state.checkDate or "").strip()
    std_codes: List[str] = [str(c).strip() for c in (state.standardCodes or []) if str(c).strip()]

    if not check_date and not std_codes:
        logger.warning("检测日期与标准编号皆为空，标准数据获取(LIMS)已跳过")
        payload: Dict[str, Any] = _build_payload(
            check_date=check_date,
            standard_codes=std_codes,
            standards=[],
            lims_status="empty",
            message="缺少检测日期与标准编号，未向 LIMS 查询标准台账",
        )
        return LimsFetchStandardOutput(rptStdAudit=json.dumps(payload, ensure_ascii=False))

    logger.info(f"标准数据获取(LIMS)，检测日期: {check_date}, 标准数: {len(std_codes)}")
    detail: Dict[str, Any] = fetch_standards_detail(check_date, std_codes)
    raw_standards: Any = detail.get("data")
    standards: List[Dict[str, Any]] = []
    if isinstance(raw_standards, list):
        for item in raw_standards:
            if isinstance(item, dict):
                standards.append(item)
    lims_status: str = str(detail.get("status") or "empty")
    message: str = str(detail.get("message") or "")

    payload = _build_payload(
        check_date=check_date,
        standard_codes=std_codes,
        standards=standards,
        lims_status=lims_status,
        message=message,
    )
    logger.info(
        f"标准数据获取(LIMS)完成，status={lims_status}, 台账{len(standards)}条, 编号{len(std_codes)}个"
    )

    return LimsFetchStandardOutput(rptStdAudit=json.dumps(payload, ensure_ascii=False))

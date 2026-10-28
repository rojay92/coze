"""审核节点：委托单一致性审核（基于 canonical 适配层做三方结构化数据交叉比对）"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import EntrustConsistencyInput, EntrustConsistencyOutput
from graphs.nodes._audit_utils import first_str, has_content
from graphs.nodes._canonical import (
    SIDE_ENTRUST,
    SIDE_ORIGIN,
    SIDE_REPORT,
    compare_canonical_field,
    compare_date_logic,
    to_canonical,
)
from graphs.nodes._crosscheck_utils import MATCH_DIFF, MATCH_PENDING, build_payload

logger = logging.getLogger(__name__)

# 本节点审核维度：(展示维度名, canonical 字段 key)
_DIMENSIONS: Tuple[Tuple[str, str], ...] = (
    ("工程信息", "project_name"),
    ("委托单位", "entrust_unit"),
    ("人员信息", "testers"),
    ("检测项目", "test_item"),
)


def _missing_entrust_payload(
    fetch_state: str,
    fetch_message: str,
    fetch_report_no: str,
    sd: Dict[str, Any],
    osd: Dict[str, Any],
) -> Dict[str, Any]:
    """构造「委托单未取到」的待确认结论（区分接口失败与无数据，不直接判不合规）"""
    if fetch_state == "error":
        reason_text: str = f"LIMS 委托单接口取数失败（{fetch_message or '未知错误'}）"
    else:
        reason_text = (
            f"LIMS 未返回委托单数据（报告编号 {fetch_report_no or '未知'}）"
            "，可能是报告编号不在 LIMS 系统中或委托单尚未录入"
        )
    return {
        "status": MATCH_PENDING,
        "matched": MATCH_PENDING,
        "summary": f"{reason_text}，无法对委托单、原始记录、报告三方信息做交叉比对，本次判定为待确认",
        "comparisons": [
            {
                "dimension": "委托单",
                "matched": MATCH_PENDING,
                "orgValue": ["未提取到"] if not has_content(osd) else [first_str(osd.get("recordNo")) or "已提取"],
                "rptValue": ["未提取到"] if not has_content(sd) else [first_str(sd.get("reportNo")) or "已提取"],
                "entrustValue": "未取到",
                "status": MATCH_PENDING,
                "summary": reason_text,
            }
        ],
    }


def entrust_consistency_node(state: EntrustConsistencyInput, config: RunnableConfig, runtime: Runtime[Context]) -> EntrustConsistencyOutput:
    """
    title: 委托单一致性审核
    desc: 先读取 LIMS 委托单取数状态，取数失败或无委托单数据时降级为待确认并说明原因（不直接判定不合规）；取到委托单时经统一字段适配层把委托单（entrustData）、原始记录（originRecordData）、报告（reportData）映射为同一套字段后交叉比对，重点审核工程信息、委托单位、人员信息、检测项目及日期的一致性，确保业务数据闭环可追溯
    integrations: LIMS系统数据获取
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    esd: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}
    osd: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}
    fetch_status: Dict[str, Any] = state.entrustFetchStatus if isinstance(state.entrustFetchStatus, dict) else {}
    fetch_state: str = str(fetch_status.get("status") or "").strip()
    fetch_message: str = str(fetch_status.get("message") or "").strip()
    fetch_report_no: str = str(fetch_status.get("reportNo") or "").strip()

    # 委托单缺失（结构化数据为空）：区分「接口取数失败」与「接口正常但无委托单数据」，统一降级为待确认
    if not has_content(esd):
        payload: Dict[str, Any] = _missing_entrust_payload(fetch_state, fetch_message, fetch_report_no, sd, osd)
        logger.warning(
            "委托单一致性审核：委托单结构化数据为空，判定为待确认（fetchState=%s）",
            fetch_state,
        )
        return EntrustConsistencyOutput(entrustAudit=json.dumps(payload, ensure_ascii=False))

    # 三方结构化数据统一映射为 canonical 字段（映射规则见 assets/canonical_fields.json）
    canon: Dict[str, Dict[str, Any]] = {
        SIDE_REPORT: to_canonical(SIDE_REPORT, sd),
        SIDE_ORIGIN: to_canonical(SIDE_ORIGIN, osd),
        SIDE_ENTRUST: to_canonical(SIDE_ENTRUST, esd),
    }

    comparisons: List[Dict[str, Any]] = [
        compare_canonical_field(dimension, canon, key) for dimension, key in _DIMENSIONS
    ]
    # 日期一致性与逻辑：委托日期 ≤ 检测日期 ≤ 报告签发日期
    comparisons.append(compare_date_logic(canon))

    payload = build_payload(
        comparisons,
        scope_label="委托单、原始记录、报告三方",
        pass_summary="委托单、原始记录、报告三方的工程信息、委托单位、人员信息、检测项目及日期等关键信息一致，业务数据闭环可追溯",
    )
    logger.info(
        "委托单一致性审核完成: status=%s, 不一致项=%s, 疑似项=%s",
        payload.get("status"),
        [item.get("dimension") for item in comparisons if item.get("status") == MATCH_DIFF],
        [item.get("dimension") for item in comparisons if item.get("matched") == "疑似不一致"],
    )
    return EntrustConsistencyOutput(entrustAudit=json.dumps(payload, ensure_ascii=False))

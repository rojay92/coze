"""审核节点：原始记录一致性审核（基于 canonical 适配层做三方结构化数据交叉比对）"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordCrosscheckInput, RecordCrosscheckOutput
from graphs.nodes._audit_utils import has_content
from graphs.nodes._canonical import (
    SIDE_ENTRUST,
    SIDE_ORIGIN,
    SIDE_REPORT,
    compare_canonical_field,
    compare_date_logic,
    to_canonical,
)
from graphs.nodes._crosscheck_utils import MATCH_DIFF, build_payload, pending_payload

logger = logging.getLogger(__name__)

# 本节点审核维度：(展示维度名, canonical 字段 key)
_DIMENSIONS: Tuple[Tuple[str, str], ...] = (
    ("检测结果", "test_result"),
    ("检测标准", "detection_std"),
    ("仪器设备", "equipment"),
    ("检测参与人员", "testers"),
)


def record_crosscheck_node(state: RecordCrosscheckInput, config: RunnableConfig, runtime: Runtime[Context]) -> RecordCrosscheckOutput:
    """
    title: 原始记录一致性审核
    desc: 对原始记录（originRecordData）、报告（reportData）、委托单（entrustData）三方结构化数据经统一字段适配层映射后做交叉比对，重点审核检测结果、检测标准、仪器设备、检测参与人员及日期等关键信息在三方之间的一致性，确保业务数据闭环可追溯；原始记录结构化数据缺失（未提供文件或解析失败）时不进行审核，结论输出待确认并说明原因，不判不合规
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    esd: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}
    osd: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}

    # 原始记录缺失（结构化数据为空）：数据取不到不算不合规，不进行审核，结论为待确认
    if not has_content(osd):
        payload: Dict[str, Any] = pending_payload(
            matched="无原始记录文件",
            reason="未取到原始记录结构化数据（未提供原始记录文件或文件解析失败），本次不进行三方一致性审核，需人工确认",
        )
        logger.info("原始记录一致性审核：原始记录结构化数据缺失，结论待确认（不进行审核）")
        return RecordCrosscheckOutput(originRecordAudit=json.dumps(payload, ensure_ascii=False))

    # 三方结构化数据统一映射为 canonical 字段（映射规则见 assets/canonical_fields.json）
    canon: Dict[str, Dict[str, Any]] = {
        SIDE_REPORT: to_canonical(SIDE_REPORT, sd),
        SIDE_ORIGIN: to_canonical(SIDE_ORIGIN, osd),
        SIDE_ENTRUST: to_canonical(SIDE_ENTRUST, esd),
    }

    comparisons: List[Dict[str, Any]] = [
        compare_canonical_field(dimension, canon, key) for dimension, key in _DIMENSIONS
    ]
    # 日期一致性与逻辑：检测日期不得晚于报告签发日期
    comparisons.append(compare_date_logic(canon))

    payload = build_payload(
        comparisons,
        scope_label="报告、原始记录、委托单三方",
        pass_summary="报告、原始记录、委托单三方的检测结果、检测标准、仪器设备、检测参与人员及日期等关键信息一致，业务数据闭环可追溯",
    )
    logger.info(
        "原始记录一致性审核完成: status=%s, 不一致项=%s, 疑似项=%s",
        payload.get("status"),
        [item.get("dimension") for item in comparisons if item.get("status") == MATCH_DIFF],
        [item.get("dimension") for item in comparisons if item.get("matched") == "疑似不一致"],
    )
    return RecordCrosscheckOutput(originRecordAudit=json.dumps(payload, ensure_ascii=False))

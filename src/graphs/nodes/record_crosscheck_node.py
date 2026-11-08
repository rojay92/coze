"""审核节点：温湿度逻辑审核（环境条件温湿度符合性 + 保留 canonical 三方交叉比对输出 originRecordAudit）"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordCrosscheckInput, RecordCrosscheckOutput, TepAuditItem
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
from tools.env_condition_extract import extract_env_items, file_name_of

logger = logging.getLogger(__name__)

# 本节点审核维度：(展示维度名, canonical 字段 key)
_DIMENSIONS: Tuple[Tuple[str, str], ...] = (
    ("检测结果", "test_result"),
    ("检测标准", "detection_std"),
    ("仪器设备", "equipment"),
    ("检测参与人员", "testers"),
)


def _origin_file_names(state: RecordCrosscheckInput) -> List[str]:
    """按原始记录文件顺序解析文件名（用于回填 tepAudit.file_name）"""
    names: List[str] = []
    for item in state.orginfiles or []:
        url = ""
        if isinstance(item, dict):
            url = str(item.get("url") or "")
        else:
            url = str(getattr(item, "url", "") or "")
        names.append(file_name_of(url))
    return names


def _audit_env_condition(
    state: RecordCrosscheckInput,
    config: RunnableConfig,
    ctx: Context,
) -> List[TepAuditItem]:
    """环境条件（温湿度）审核：逐份原始记录抽取实际值与检测依据要求并判定"""
    texts: List[str] = [str(text) for text in (state.originTexts or [])]
    if not texts:
        logger.info("环境条件（温湿度）审核：无原始记录文本，不进行判断")
        return []
    raw_items: List[Dict[str, Any]] = extract_env_items(ctx, config, texts, _origin_file_names(state))
    items: List[TepAuditItem] = []
    for raw in raw_items:
        try:
            items.append(TepAuditItem(**raw))
        except Exception as exc:  # 单条异常不影响整体审核
            logger.warning("环境条件审核条目构造失败: %s", exc)
            continue
    logger.info(
        "环境条件（温湿度）审核完成: 条目=%s, 结论=%s",
        len(items),
        [item.status for item in items],
    )
    return items


def record_crosscheck_node(state: RecordCrosscheckInput, config: RunnableConfig, runtime: Runtime[Context]) -> RecordCrosscheckOutput:
    """
    title: 温湿度逻辑审核
    desc: 主职责是环境条件温湿度逻辑审核——逐份原始记录抽取实际温度/湿度记录，并与该记录检测依据条款中的温湿度要求原文比对，判断实际值是否落在标准允许上下限内；实际值或标准要求取不到时不进行判断（结论为需确认），多时段记录取最差，结果输出到 tepAudit。同一节点仍保留原始记录三方交叉比对：对原始记录（originRecordData）、报告（reportData）、委托单（entrustData）三方结构化数据经统一字段适配层映射后交叉比对，审核检测结果、检测标准、仪器设备、检测参与人员及日期等关键信息的一致性；原始记录结构化数据缺失（未提供文件或解析失败）时不进行比对，结论待确认并说明原因，结果输出到 originRecordAudit
    """
    ctx = runtime.context

    # 环境条件（温湿度）审核：与结构化三方比对相互独立，先算出结果，两条返回路径都带上
    tep_audit: List[TepAuditItem] = _audit_env_condition(state, config, ctx)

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
        return RecordCrosscheckOutput(
            originRecordAudit=json.dumps(payload, ensure_ascii=False),
            tepAudit=tep_audit,
        )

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
    return RecordCrosscheckOutput(
        originRecordAudit=json.dumps(payload, ensure_ascii=False),
        tepAudit=tep_audit,
    )

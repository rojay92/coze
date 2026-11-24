"""
    title: 委托单样品信息一致性审核
    desc: 委托单样品信息一致性审核（原「委托单审核结果透传」）：按 10 个样品信息字段对报告/原始记录（逐份）/委托单三方逐项比对，产出 entrustSampleAudit
"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import OriginBaseDataItem, StageMultiEntrustSyncInput, StageMultiEntrustSyncOutput
from graphs.nodes._audit_utils import ENTRUST_INVALID_SKIP_REASON, has_content
from graphs.nodes._validity_flag import (
    FLAG_NOT_FOUND,
    MSG_ENTRUST_INVALID,
    MSG_NO_ENTRUST,
    is_entrust_broken,
    read_flag_status,
)
from graphs.nodes._entrust_compare import FieldSources, build_payload, origin_views

logger = logging.getLogger(__name__)

# 样品信息字段清单（自「委托单基础信息一致性审核」迁入，基础信息 7 字段仍留在该节点）
_SAMPLE_FIELD_SOURCES: FieldSources = (
    (
        "样品名称",
        {
            "report": ("sampleName",),
            "origin": ("sample.sampleName", "sampleName"),
            "entrust": ("sampleName",),
        },
    ),
    (
        "样品等级",
        {
            "report": ("sampleLevel", "sampleGrade"),
            "origin": ("sample.sampleLevel", "sampleLevel", "sampleGrade"),
            "entrust": ("productQualityLevel", "sampleLevel"),
        },
    ),
    (
        "样品数量",
        {
            "report": ("sampleAmount", "sampleCount"),
            "origin": ("sampleAmount", "sampleCount", "sample.sampleAmount"),
            "entrust": ("sampleAmount", "sampleCount"),
        },
    ),
    (
        "出厂日期",
        {
            "report": ("factoryDate", "manufactureDate"),
            "origin": ("factoryDate", "manufactureDate"),
            "entrust": ("factoryDate", "manufactureDate", "productionDate"),
        },
    ),
    (
        "批号",
        {
            "report": ("batchNo", "batchEntrance"),
            "origin": ("batchNo", "batchEntrance"),
            "entrust": ("batchEntrance", "batchNo"),
        },
    ),
    (
        "代表部位",
        {
            "report": ("representativeParts", "representPart"),
            "origin": ("representativeParts", "representPart"),
            "entrust": ("representativeParts", "representPart"),
        },
    ),
    (
        "样品状态",
        {
            "report": ("sampleShape", "sampleState"),
            "origin": ("sampleShape", "sampleState"),
            "entrust": ("sampleShape", "sampleState"),
        },
    ),
    (
        "生产单位",
        {
            "report": ("manufacturer", "producer"),
            "origin": ("manufacturer", "producer"),
            "entrust": ("manufacturer", "producer"),
        },
    ),
    (
        "规格型号",
        {
            "report": ("specificationModel", "specModel", "specification"),
            "origin": ("specificationModel", "specModel", "specification"),
            "entrust": ("specificationModel", "specModel", "specification"),
        },
    ),
    (
        "龄期",
        {
            "report": ("agePeriod", "age"),
            "origin": ("agePeriod", "age"),
            "entrust": ("agePeriod", "age"),
        },
    ),
)

_OUTPUT_LABEL: str = "委托单样品信息一致性审核"


def stage_multi_entrust_sync_node(
    state: StageMultiEntrustSyncInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StageMultiEntrustSyncOutput:
    """
    title: 委托单样品信息一致性审核
    desc: 从 reportData（报告）、entrustData（委托单）、originBaseData（原始记录，逐份）三方数据中按 10 个样品信息固定字段（样品名称、样品等级、样品数量、出厂日期、批号、代表部位、样品状态、生产单位、规格型号、龄期）逐项比对，输出 entrustSampleAudit（JSON 字符串：label + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）；**明细口径为全量列出**：details 按「原始记录份数 × 10 个字段」平铺、无论是否一致、无论三方是否有该栏位都产出一行（三方均无该栏位写「无此栏位」、结论一致、不制造问题），两侧均有值且不同才判不一致；某份原始记录完全未提供样品信息（现场检测等无样品记录，含样品字段为扁平结构的情形）时该份 10 项判待确认（数据缺失无法比对）；任一方整份数据缺失时该子项取值写「报告/原始记录/委托单文件不存在」并判待确认，字段级缺失写「未提取到」判待确认；subStatus 取值为 一致/不一致/待确认，status 取值为 通过/不通过/待确认，按 不一致>待确认>一致 取最差。本节点同时是委托单分支的末尾节点（原「委托单审核结果透传」）；当委托单不可用（InvalidEntrust.status∈{1,2}：1=未获取到 / 2=委托单无效）时，**仍按 10 个固定字段全量产出明细**（委托单侧取值写「未获取到委托单文件」/「委托单无效」、subStatus=待确认），并在结果中附加 skipped/skippedReason 留痕，不清空 details
    """
    _ = config
    _ = runtime

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    origin_items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    views: List[Tuple[int, str, Dict[str, Any]]] = origin_views(origin_items)

    if is_entrust_broken(state.InvalidEntrust):
        flag: str = read_flag_status(state.InvalidEntrust)
        broken_reason: str = MSG_NO_ENTRUST if flag == FLAG_NOT_FOUND else MSG_ENTRUST_INVALID
        logger.warning(
            "委托单不可用（%s），仍按 10 个固定字段全量列出委托单样品信息一致性审核明细",
            broken_reason,
        )
        broken_payload: Dict[str, Any] = build_payload(
            sd, {}, views, _SAMPLE_FIELD_SOURCES, _OUTPUT_LABEL,
            sample_missing_same=True,
            entrust_broken_reason=broken_reason,
        )
        broken_payload["skipped"] = True
        broken_payload["skippedReason"] = ENTRUST_INVALID_SKIP_REASON
        return StageMultiEntrustSyncOutput(
            entrustSampleAudit=json.dumps(broken_payload, ensure_ascii=False),
        )

    esd: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}

    if not has_content(esd):
        logger.warning("委托单样品信息一致性审核：未取到委托单结构化数据，逐字段按「委托单文件不存在」说明并判待确认")

    payload: Dict[str, Any] = build_payload(
        sd, esd, views, _SAMPLE_FIELD_SOURCES, _OUTPUT_LABEL, sample_missing_same=True
    )

    logger.info(
        "委托单样品信息一致性审核完成：原始记录 %d 份，明细 %d 条，结论 %s",
        len(origin_items),
        len(payload["details"]),
        payload["status"],
    )
    return StageMultiEntrustSyncOutput(
        entrustSampleAudit=json.dumps(payload, ensure_ascii=False),
    )

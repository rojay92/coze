"""审核节点：委托单基础信息一致性审核（报告/原始记录逐份/委托单三方按 7 个字段比对，拆为「基础信息 5 项」与「检测项目参数 2 项」两路输出）"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import EntrustConsistencyInput, EntrustConsistencyOutput, OriginBaseDataItem
from graphs.nodes._audit_utils import build_skipped_payload, has_content
from graphs.nodes._validity_flag import is_entrust_broken
from graphs.nodes._entrust_compare import FieldSources, build_payload, origin_views

logger = logging.getLogger(__name__)

# 字段清单拆分（样品信息 10 字段已迁至「委托单样品信息一致性审核」节点）
# (展示字段名, 各侧取值候选键路径)。路径支持点号取嵌套字段（sample 为数组时自动展开）
# ① 基础信息 5 项 → entrustContextAudit
_CONTEXT_FIELD_SOURCES: FieldSources = (
    (
        "工程名称",
        {
            "report": ("engName", "projectName"),
            "origin": ("engName", "projectName"),
            "entrust": ("engNameNew", "engName", "projectName"),
        },
    ),
    (
        "委托单位",
        {
            "report": ("entrustUnit",),
            "origin": ("entrustUnit",),
            "entrust": ("entrustUnit", "委托单位"),
        },
    ),
    (
        "建设单位",
        {
            "report": ("buildUnit", "constructionBuildUnit"),
            "origin": ("buildUnit", "constructionBuildUnit"),
            "entrust": ("buildUnit", "建设单位"),
        },
    ),
    (
        "施工单位",
        {
            "report": ("constructionUnit", "buildCompany"),
            "origin": ("constructionUnit", "buildCompany"),
            "entrust": ("constructionUnit", "施工单位"),
        },
    ),
    (
        "监理单位",
        {
            "report": ("supervisionUnit", "superviseUnit"),
            "origin": ("supervisionUnit", "superviseUnit"),
            "entrust": ("supervisionUnit", "监理单位"),
        },
    ),
)

# ② 检测项目 + 检测参数 2 项 → entrustParamAudit
_PARAM_FIELD_SOURCES: FieldSources = (
    (
        "检测项目",
        {
            "report": ("archivesName", "testItem"),
            "origin": ("archivesName", "testItem"),
            "entrust": ("parName", "archivesName"),
        },
    ),
    (
        "检测参数",
        {
            "report": ("paramName",),
            "origin": ("paramName", "testParams"),
            "entrust": ("testParams", "paramName"),
        },
    ),
)

_CONTEXT_LABEL: str = "委托单基础信息一致性审核"
_PARAM_LABEL: str = "委托单检测项目参数一致性审核"


def entrust_consistency_node(state: EntrustConsistencyInput, config: RunnableConfig, runtime: Runtime[Context]) -> EntrustConsistencyOutput:
    """
    title: 委托单基础信息一致性审核
    desc: 从 reportData（报告）、entrustData（委托单）、originBaseData（原始记录，逐份）三方数据中按 7 个固定字段逐项比对，并拆成两个输出变量：① entrustContextAudit（label=委托单基础信息一致性审核）覆盖 5 项——工程名称、委托单位、建设单位、施工单位、监理单位；② entrustParamAudit（label=委托单检测项目参数一致性审核）覆盖 2 项——检测项目、检测参数。两变量格式一致（JSON 字符串：label + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]），details 均按「原始记录份数 × 字段」平铺、index 各自从 1 连续；任一方整份数据缺失时该子项取值写「报告/原始记录/委托单文件不存在」并判待确认（数据缺失无法比对），字段级缺失写「未提取到」判待确认（有栏位但值缺失），三方均无该字段（完全无栏位或占位符）则不产出该项（不判定、不判待确认），两侧均有值且不同才判不一致；subStatus 取值为 一致/不一致/待确认，status 取值为 通过/不通过/待确认，按 不一致>待确认>一致 取最差（样品信息 10 个字段由「委托单样品信息一致性审核」节点产出 entrustSampleAudit）；当委托单不可用（InvalidEntrust.status∈{1,2}：1=未获取到 / 2=委托单无效）时，本节点直接跳过上述两个维度，输出 {"label":...,"status":"待确认","skipped":true,"skippedReason":"委托单无效，跳过审核","details":[]}（未执行审核，计入待确认）
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    if is_entrust_broken(state.InvalidEntrust):
        logger.warning("委托单不可用（InvalidEntrust.status=1 未获取到 / 2 委托单无效），跳过委托单基础信息一致性审核与委托单检测项目参数一致性审核")
        return EntrustConsistencyOutput(
            entrustContextAudit=json.dumps(build_skipped_payload(_CONTEXT_LABEL), ensure_ascii=False),
            entrustParamAudit=json.dumps(build_skipped_payload(_PARAM_LABEL), ensure_ascii=False),
        )

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    esd: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}

    if not has_content(esd):
        logger.warning("委托单基础信息一致性审核：未取到委托单结构化数据，逐字段按「委托单文件不存在」说明并判一致")

    origin_items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    views: List[Tuple[int, str, Dict[str, Any]]] = origin_views(origin_items)

    context_payload: Dict[str, Any] = build_payload(sd, esd, views, _CONTEXT_FIELD_SOURCES, _CONTEXT_LABEL)
    param_payload: Dict[str, Any] = build_payload(sd, esd, views, _PARAM_FIELD_SOURCES, _PARAM_LABEL)

    logger.info(
        "委托单基础信息一致性审核完成：原始记录 %d 份；entrustContextAudit 明细 %d 条/结论 %s；entrustParamAudit 明细 %d 条/结论 %s",
        len(origin_items),
        len(context_payload["details"]),
        context_payload["status"],
        len(param_payload["details"]),
        param_payload["status"],
    )
    return EntrustConsistencyOutput(
        entrustContextAudit=json.dumps(context_payload, ensure_ascii=False),
        entrustParamAudit=json.dumps(param_payload, ensure_ascii=False),
    )

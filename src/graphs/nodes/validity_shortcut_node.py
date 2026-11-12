"""有效性收口节点：把不在本次审核范围内的维度统一改写为空结论（格式与原审核结果一致，不新增任何属性）"""
import json
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ValidityShortcutInput, ValidityShortcutOutput
from graphs.nodes._audit_utils import (
    build_empty_audit,
    drop_invalid_file_items,
    read_invalid_origin_indices,
)
from graphs.nodes._validity_flag import is_rpt_broken, origin_broken

logger = logging.getLogger(__name__)

# 报告侧维度标签（跳过时用于生成空结论，保持 label 与节点一致）
_RPT_LABELS: Dict[str, str] = {
    "rptCoverAudit": "报告封面审核",
    "rptNoAudit": "报告编号合规性审核",
    "rptStdAudit": "标准有效性审核",
    "rptDateAudit": "报告日期逻辑性审核",
    "rptDataAudit": "报告结果一致性审核",
    "rptContextAudit": "报告基础信息审核",
    "rptDevAudit": "仪器有效性审核",
    "rptQualificationAudit": "资质范围审核",
}

# 原始记录侧维度标签
_ORIGIN_LABELS: Dict[str, str] = {
    "originNoAudit": "原始记录编号合规性审核",
    "originStdAudit": "原始记录检测标准一致性审核",
    "originContextAudit": "原始记录内容审核",
    "originDevAudit": "原始记录仪器一致性审核",
    "originJudgAudit": "原始记录判定标准一致性审核",
    "originTepAudit": "温湿度逻辑性审核",
    "originDateAudit": "原始记录日期逻辑性审核",
}

# 委托单侧维度标签（多源数据审核分组）
_ENTRUST_LABELS: Dict[str, str] = {
    "entrustContextAudit": "委托单基础信息一致性审核",
    "entrustParamAudit": "委托单检测项目参数一致性审核",
    "entrustSampleAudit": "委托单样品信息一致性审核",
}

# 报告无效时仍需执行的原始记录维度（原始记录内容格式审核 + 日期逻辑 + 温湿度逻辑）
_ORIGIN_KEEP_WHEN_RPT_INVALID: List[str] = ["originContextAudit", "originDateAudit", "originTepAudit"]


def _empty_text(label: str) -> str:
    return json.dumps(build_empty_audit(label), ensure_ascii=False)


def _skip_text(raw: Any, label: str) -> str:
    if isinstance(raw, str) and raw.strip():
        return _empty_text(label)
    return raw if isinstance(raw, str) else ""


def validity_shortcut_node(
    state: ValidityShortcutInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ValidityShortcutOutput:
    """
    title: 有效性收口
    desc: 依据 InvalidRpt（0=正常 / 1=未获取到报告文件 / 2=报告文件无效）与 InvalidOrigin（0=已获取 / 1=未获取到；文件有效性看 fileItem.itemStatus，0=正常 / 1=无效）标记统一收口审核结论：报告不可用（1 或 2）时，除原始记录内容格式审核、原始记录日期逻辑审核、温湿度逻辑审核外，其余报告侧维度、报告相关多源维度、委托单维度、合规与资质维度全部改写为空结论；原始记录整体不可用（未获取到，或已获取但全部文件无效）时，多源数据审核分组下全部原始记录维度与委托单维度改写为空结论；原始记录部分文件无效时，按 fileIndex 从各原始记录维度中剔除该文件结果。空结论沿用原有结构（label + status="" + details=[]），不新增 skipped 等任何属性，汇总侧据此判定为「未执行」
    """
    # InvalidRpt：0=正常 / 1=未获取到报告文件 / 2=报告文件无效（1、2 均视为不可用）
    # InvalidOrigin：0=已获取（文件有效性看 fileItem.itemStatus，0=正常 / 1=无效）/ 1=未获取到
    rpt_invalid: bool = is_rpt_broken(state.InvalidRpt)
    origin_unusable: bool = origin_broken(state.InvalidOrigin)
    invalid_indexes: List[int] = read_invalid_origin_indices(state.InvalidOrigin)

    def _rpt_result(raw: Any, key: str) -> str:
        label: str = _RPT_LABELS.get(key, key)
        if rpt_invalid:
            return _empty_text(label)
        return raw if isinstance(raw, str) else ""

    def _origin_result(raw: Any, key: str) -> str:
        label: str = _ORIGIN_LABELS.get(key, key)
        if origin_unusable:
            return _empty_text(label)
        if rpt_invalid and key not in _ORIGIN_KEEP_WHEN_RPT_INVALID:
            return _empty_text(label)
        if invalid_indexes:
            return drop_invalid_file_items(raw, invalid_indexes, label)
        return raw if isinstance(raw, str) else ""

    def _entrust_result(raw: Any, key: str) -> str:
        label: str = _ENTRUST_LABELS.get(key, key)
        if rpt_invalid or origin_unusable:
            return _empty_text(label)
        return raw if isinstance(raw, str) else ""

    qualification: Any = state.rptQualificationAudit if isinstance(state.rptQualificationAudit, dict) else {}
    qualification_out: Dict[str, Any] = (
        build_empty_audit(_RPT_LABELS["rptQualificationAudit"]) if rpt_invalid else qualification
    )

    logger.info(
        "有效性收口完成：报告无效=%s，原始记录整体无效=%s，剔除无效文件=%s",
        rpt_invalid,
        origin_unusable,
        invalid_indexes,
    )

    return ValidityShortcutOutput(
        rptCoverAudit=_rpt_result(state.rptCoverAudit, "rptCoverAudit"),
        rptNoAudit=_rpt_result(state.rptNoAudit, "rptNoAudit"),
        rptStdAudit=_rpt_result(state.rptStdAudit, "rptStdAudit"),
        rptDateAudit=_rpt_result(state.rptDateAudit, "rptDateAudit"),
        rptDataAudit=_rpt_result(state.rptDataAudit, "rptDataAudit"),
        rptContextAudit=_rpt_result(state.rptContextAudit, "rptContextAudit"),
        rptDevAudit=_rpt_result(state.rptDevAudit, "rptDevAudit"),
        rptQualificationAudit=qualification_out,
        originNoAudit=_origin_result(state.originNoAudit, "originNoAudit"),
        originStdAudit=_origin_result(state.originStdAudit, "originStdAudit"),
        originContextAudit=_origin_result(state.originContextAudit, "originContextAudit"),
        originDevAudit=_origin_result(state.originDevAudit, "originDevAudit"),
        originJudgAudit=_origin_result(state.originJudgAudit, "originJudgAudit"),
        originTepAudit=_origin_result(state.originTepAudit, "originTepAudit"),
        originDateAudit=_origin_result(state.originDateAudit, "originDateAudit"),
        entrustContextAudit=_entrust_result(state.entrustContextAudit, "entrustContextAudit"),
        entrustParamAudit=_entrust_result(state.entrustParamAudit, "entrustParamAudit"),
        entrustSampleAudit=_entrust_result(state.entrustSampleAudit, "entrustSampleAudit"),
    )

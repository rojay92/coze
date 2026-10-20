"""报告侧抽取汇聚节点：收拢报告编号抽取 / 报告基础数据抽取 / 报告封面抽取三条并行分支，并把封面中缺失的基础字段回填到报告结构化数据。"""
from typing import Any, Dict

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ReportExtractGroupInput, ReportExtractGroupOutput

# 封面字段 → 报告结构化字段（仅在报告侧缺失时回填，保持原有字段完整度）
_COVER_FILL_MAP: Dict[str, str] = {
    "reportNo": "reportNo",
    "engName": "engName",
    "entrustUnit": "entrustUnit",
    "sampleName": "sampleName",
    "sampleNo": "sampleNo",
    "entrustDate": "entrustDate",
    "testDate": "testDate",
    "archivesName": "archivesName",
    "issueDate": "issueDate",
    "testUnit": "testUnit",
    "testCategory": "testCategory",
}


def _is_blank(value: Any) -> bool:
    """判断字段是否为空（None / 空串 / 空列表 / 空字典）"""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) == 0
    return False


def _merge_cover_into_report(report_data: dict, cover_data: dict) -> dict:
    """把封面中明确存在、且报告侧为空的字段回填到报告结构化数据"""
    merged: Dict[str, Any] = dict(report_data) if isinstance(report_data, dict) else {}
    if not isinstance(cover_data, dict) or not cover_data.get("isCover"):
        return merged

    for cover_key, report_key in _COVER_FILL_MAP.items():
        cover_value = cover_data.get(cover_key)
        if _is_blank(cover_value):
            continue
        if _is_blank(merged.get(report_key)):
            merged[report_key] = cover_value

    # 封面明确为封面时，记录封面识别结果，供后续审核节点追溯
    merged["cover"] = {"isCover": True, "coverData": cover_data}
    return merged


def report_extract_group_node(
    state: ReportExtractGroupInput, config: RunnableConfig, runtime: Runtime[Context]
) -> ReportExtractGroupOutput:
    """
    title: 报告侧抽取汇聚
    desc: 报告侧三条并行分支（报告编号抽取 / 报告基础数据抽取 / 报告封面抽取）之后的汇聚节点。用一条汇聚边把同一父节点（报告数据提取）的并行子节点收拢，并把封面抽取结果中报告侧缺失的基础字段（报告编号、工程名称、委托单位、样品信息、检测类别、签发日期、检测单位等）回填到报告结构化数据；再与原始记录侧汇聚节点一起进入委托单获取节点。封面抽取失败或无封面时原样透传，不阻断流程。
    """
    merged_report = _merge_cover_into_report(state.reportData, state.coverData)
    return ReportExtractGroupOutput(
        reportData=merged_report,
        coverData=state.coverData if isinstance(state.coverData, dict) else {},
        ok=True,
    )

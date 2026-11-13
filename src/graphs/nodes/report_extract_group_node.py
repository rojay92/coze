"""报告侧抽取汇聚节点：收拢报告编号抽取 / 报告基础数据抽取 / 报告封面抽取三条并行分支，
按「编号权威回填 → 封面缺失字段回填」顺序合并到报告结构化数据。"""
import json
import logging
import re
import unicodedata
from typing import Any, Dict

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ReportExtractGroupInput, ReportExtractGroupOutput
from graphs.nodes.format_audit_node import _report_valid

logger = logging.getLogger(__name__)


def _judge_invalid_rpt(report_text: str, merged_report: Dict[str, Any], has_files: bool) -> str:
    """报告有效性判定（唯一权威产出）：文件缺失 / 无可读正文 / 内容不足均判无效

    status 三态：0=正常；1=未获取到报告文件；2=报告文件无效。
    判定口径与 format_audit 的 _report_valid 完全一致（复用同一函数），避免两处口径漂移。
    """
    if not has_files:
        return json.dumps({"status": "1", "message": "未获取到报告文件"}, ensure_ascii=False)
    text: str = report_text if isinstance(report_text, str) else ""
    merged: Dict[str, Any] = merged_report if isinstance(merged_report, dict) else {}
    valid: bool = _report_valid(text, merged)
    payload: Dict[str, str] = (
        {"status": "0", "message": "正常"} if valid else {"status": "2", "message": "报告文件无效"}
    )
    return json.dumps(payload, ensure_ascii=False)


# 封面字段 → 报告结构化字段（仅在报告侧缺失时回填，保持原有字段完整度）
_COVER_FILL_MAP: Dict[str, str] = {
    "reportNo": "reportNo",
    "engName": "engName",
    "entrustUnit": "entrustUnit",
    "sampleName": "sampleName",
    "sampleNo": "sampleNo",
    "entrustDate": "entrustDate",
    "testDate": "testDate",
    "detectionDate": "detectionDate",
    "archivesName": "archivesName",
    "issueDate": "issueDate",
    "testUnit": "testUnit",
    "testCategory": "testCategory",
}

# 编号类字段：权威值来自编号抽取节点（统一变量），汇聚时覆盖基础数据抽取产出的暂定值
_NUMBER_KEYS: tuple = ("reportNo", "entrustNo", "taskNo", "sampleNo")


def _norm_no(value: Any) -> str:
    """编号比较归一化：全半角、破折号、空白归一，字母忽略大小写"""
    if value is None:
        return ""
    text: str = unicodedata.normalize("NFKC", str(value)).strip()
    text = re.sub(r"[－—–−]", "-", text)
    text = re.sub(r"\s+", "", text)
    return text.casefold()


def _detect_number_conflict(report_data: dict, cover_data: dict) -> Dict[str, Any]:
    """比对封面与正文编号：两者都非空且归一化后不同时留痕，供编号审核/汇总提示人工确认"""
    conflicts: Dict[str, Any] = {}
    for key in _NUMBER_KEYS:
        report_value: Any = report_data.get(key)
        cover_value: Any = cover_data.get(key)
        report_norm: str = _norm_no(report_value)
        cover_norm: str = _norm_no(cover_value)
        if report_norm and cover_norm and report_norm != cover_norm:
            conflicts[key] = {"report": str(report_value).strip(), "cover": str(cover_value).strip()}
    if conflicts:
        logger.warning("封面与正文编号不一致（留痕待人工确认）：%s", conflicts)
    return conflicts


def _is_blank(value: Any) -> bool:
    """判断字段是否为空（None / 空串 / 空列表 / 空字典）"""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) == 0
    return False


def _fill_authoritative_numbers(report_data: dict, numbers: Dict[str, str]) -> dict:
    """用编号抽取节点产出的统一变量覆盖报告结构化数据中的编号暂定值，并重建 numberDetail"""
    merged: Dict[str, Any] = dict(report_data) if isinstance(report_data, dict) else {}
    filled: Dict[str, str] = {}
    for key in _NUMBER_KEYS:
        value: str = numbers.get(key) or ""
        if not value.strip():
            continue
        merged[key] = value
        filled[key] = value
    if filled:
        merged["numberDetail"] = {k: merged.get(k) for k in _NUMBER_KEYS if merged.get(k)}
    return merged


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
    # 封面 vs 正文编号一致性留痕：封面回填只在报告侧为空时生效，两者都非空且不一致时需人工确认
    number_conflict: Dict[str, Any] = _detect_number_conflict(merged, cover_data)
    if number_conflict:
        merged["numberConflict"] = number_conflict
    return merged


def report_extract_group_node(
    state: ReportExtractGroupInput, config: RunnableConfig, runtime: Runtime[Context]
) -> ReportExtractGroupOutput:
    """
    title: 报告侧抽取汇聚
    desc: 报告侧三条并行分支（报告编号抽取 ∥ 报告基础数据抽取 ∥ 报告封面抽取）的汇聚节点。先把编号抽取产出的统一变量（报告编号/委托编号/任务编号/样品编号）权威回填覆盖报告结构化数据中的暂定值并重建 numberDetail，再把封面抽取结果中报告侧缺失的基础字段（工程名称、委托单位、样品信息、检测类别、签发日期、检测单位等）回填；最后与原始记录侧汇聚节点一起进入委托单获取节点。封面抽取失败或无封面时原样透传，不阻断流程。
    """
    numbers: Dict[str, str] = {
        "reportNo": state.reportNo,
        "entrustNo": state.entrustNo,
        "taskNo": state.taskNo,
        "sampleNo": state.sampleNo,
    }
    authoritative_merged: Dict[str, Any] = _fill_authoritative_numbers(state.reportData, numbers)
    merged_report: Dict[str, Any] = _merge_cover_into_report(authoritative_merged, state.coverData)
    invalid_rpt: str = _judge_invalid_rpt(state.reportText, merged_report, bool(state.reportfiles))
    return ReportExtractGroupOutput(
        reportData=merged_report,
        coverData=state.coverData if isinstance(state.coverData, dict) else {},
        ok=True,
        InvalidRpt=invalid_rpt,
    )

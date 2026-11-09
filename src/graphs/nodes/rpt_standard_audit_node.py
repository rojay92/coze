"""原始记录标准一致性审核节点：只比对报告与原始记录两侧提取出的标准是否一致，输出 originStdAudit / originJudgAudit JSON

设计约束（业务口径）：
- 入参只保留 reportData 与 originRecordData 两路结构化数据，其余（报告全文、LIMS 标准台账、领域/检测项目、
  原始记录文件列表、原始记录标准审核结果）全部不再消费；
- 只要能拿到两侧标准即只做「一致性比对」，不做标准废止/版本新旧/适配性判断；
- 数据缺失（任一侧解析不到标准）时不做比对，结论输出「待确认」并说明原因。
"""
import json
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.nodes._llm_helper import call_review_llm
from graphs.state import RptStandardAuditInput, RptStandardAuditOutput
from tools.std_basis import basis_equal, judg_basis, normalize_code

logger = logging.getLogger(__name__)

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
# 数据取不到 / 无法比对：统一输出「待确认」，不判不合规
_STATUS_UNKNOWN: str = "待确认"

# 判定依据一致性三态结论，与下游（summary_audit / report_webview）约定保持一致
_JUDG_PASS: str = "通过"
_JUDG_FAIL: str = "不通过"
_JUDG_UNKNOWN: str = "无法判定"

_LABEL_STD: str = "原始记录检测标准一致性审核"
_LABEL_JUDG: str = "原始记录判定标准一致性审核"
_MATCHED_SAME: str = "一致"
_MATCHED_DIFF: str = "不一致"
_MATCHED_UNKNOWN: str = "无法判定"

# 结构化标准数组里可能出现的编号字段别名
_CODE_KEYS: List[str] = ["code", "codeNo", "stdCode", "standard_code", "标准编号", "编号"]


def _std_list(value: Any) -> List[str]:
    """归一化为标准编号字符串列表（兼容字符串数组与对象数组）"""
    result: List[str] = []
    if not isinstance(value, list):
        return result
    for item in value:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
        elif isinstance(item, dict):
            code: Any = ""
            for key in _CODE_KEYS:
                candidate: Any = item.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    code = candidate
                    break
            if isinstance(code, str) and code.strip():
                result.append(code.strip())
    return result


def _dedup(items: List[str]) -> List[str]:
    """按归一化编号去重，保留首次出现的原始写法"""
    seen: Dict[str, str] = {}
    for item in items:
        key: str = normalize_code(item)
        if key and key not in seen:
            seen[key] = item
    return list(seen.values())


def _report_standards(report_data: Dict[str, Any]) -> List[str]:
    """报告侧检测依据标准编号（仅取结构化 detectionStandards）"""
    if not isinstance(report_data, dict):
        return []
    return _dedup(_std_list(report_data.get("detectionStandards")))


def _origin_standards(origin_data: Dict[str, Any]) -> List[str]:
    """原始记录侧检测依据标准编号（仅取结构化 detectionStandards）"""
    if not isinstance(origin_data, dict):
        return []
    return _dedup(_std_list(origin_data.get("detectionStandards")))


def _code_keys(standards: List[str]) -> List[str]:
    """标准编号归一化集合（排序后用于集合比对）"""
    keys: List[str] = []
    for item in standards:
        key: str = normalize_code(item)
        if key and key not in keys:
            keys.append(key)
    return sorted(keys)


def _same_standards(origin_std: List[str], report_std: List[str]) -> bool:
    """两侧标准编号集合是否完全一致"""
    return _code_keys(origin_std) == _code_keys(report_std)


def _diff_standards(origin_std: List[str], report_std: List[str]) -> str:
    """生成「仅报告 / 仅原始记录」差异说明"""
    report_keys: List[str] = _code_keys(report_std)
    origin_keys: List[str] = _code_keys(origin_std)
    only_report: List[str] = [code for code in report_std if normalize_code(code) not in origin_keys]
    only_origin: List[str] = [code for code in origin_std if normalize_code(code) not in report_keys]
    parts: List[str] = []
    if only_report and len(only_report) < len(report_keys):
        parts.append(f"仅报告：{'、'.join(only_report)}")
    if only_origin and len(only_origin) < len(origin_keys):
        parts.append(f"仅原始记录：{'、'.join(only_origin)}")
    return "；".join(parts)


def _normalize_matched(value: Any) -> str:
    """归一化一致性结论"""
    text: str = str(value or "").strip()
    if text in ("一致", "是", "相同", "相符", _MATCHED_SAME):
        return _MATCHED_SAME
    if text in ("不一致", "否", "不同", "不符", _MATCHED_DIFF):
        return _MATCHED_DIFF
    return _MATCHED_UNKNOWN


def _dump(payload: Dict[str, Any], label: str) -> str:
    """序列化为 JSON 字符串，并注入该输出变量的 label"""
    payload.setdefault("label", label)
    return json.dumps(payload, ensure_ascii=False)


def _judg_payload(rpt_judg: str, org_judg: str) -> Dict[str, Any]:
    """判定依据标准一致性：只比对两侧提取出的判定依据标准，缺任一侧即无法判定"""
    if not rpt_judg and not org_judg:
        reason: str = "报告与原始记录均未解析出判定依据标准，无法比对，需人工确认"
        return {
            "status": _JUDG_UNKNOWN,
            "matched": _MATCHED_UNKNOWN,
            "orgJudg": "",
            "rptJudg": "",
            "summary": reason,
        }
    if not rpt_judg:
        return {
            "status": _JUDG_UNKNOWN,
            "matched": _MATCHED_UNKNOWN,
            "orgJudg": org_judg,
            "rptJudg": "",
            "summary": "报告未解析出判定依据标准，无法与原始记录比对，需人工确认",
        }
    if not org_judg:
        return {
            "status": _JUDG_UNKNOWN,
            "matched": _MATCHED_UNKNOWN,
            "orgJudg": "",
            "rptJudg": rpt_judg,
            "summary": "原始记录未解析出判定依据标准，无法与报告比对，需人工确认",
        }

    same: bool
    note: str
    same, note = basis_equal(org_judg, rpt_judg)
    return {
        "status": _JUDG_PASS if same else _JUDG_FAIL,
        "matched": _MATCHED_SAME if same else _MATCHED_DIFF,
        "orgJudg": org_judg,
        "rptJudg": rpt_judg,
        "summary": note,
    }


def rpt_standard_audit_node(
    state: RptStandardAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptStandardAuditOutput:
    """
    title: 原始记录标准一致性审核
    desc: 只消费报告结构化数据与原始记录结构化数据，比对两侧提取出的检测依据标准（detectionStandards）与判定依据标准（judgStandards）是否一致（输出固定带 label：originStdAudit=原始记录检测标准一致性审核、originJudgAudit=原始记录判定标准一致性审核），不做标准废止、版本新旧、适配性判断；任一侧未解析出标准编号时不做比对，结论输出待确认并说明原因（reason）；报告未标注而原始记录有标准时判不通过。输出 originStdAudit、originJudgAudit 两个 JSON。
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    origin_data: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}

    rpt_std: List[str] = _report_standards(report_data)
    org_std: List[str] = _origin_standards(origin_data)
    rpt_judg: str = judg_basis(report_data, "")
    org_judg: str = judg_basis(origin_data, "")
    judg_payload: Dict[str, Any] = _judg_payload(rpt_judg, org_judg)

    # 两侧都取不到标准编号：数据缺失，不比对
    if not rpt_std and not org_std:
        reason: str = "报告与原始记录均未解析出检测依据标准编号（未提供或解析失败），无法比对，需人工确认"
        logger.info("标准一致性审核：两侧均未解析到标准编号，结论待确认")
        payload: Dict[str, Any] = {
            "status": _STATUS_UNKNOWN,
            "matched": _MATCHED_UNKNOWN,
            "reason": reason,
            "summary": reason,
            "orgStd": [],
            "rptStd": [],
        }
        return RptStandardAuditOutput(originStdAudit=_dump(payload, _LABEL_STD), originJudgAudit=_dump(judg_payload, _LABEL_JUDG))

    # 报告未标注标准、原始记录有：报告内容缺陷，判不通过
    if not rpt_std:
        summary: str = "报告未标注检测依据标准编号，与原始记录不一致"
        logger.info("标准一致性审核：报告未标注标准编号，判定不一致")
        payload = {
            "status": _STATUS_FAIL,
            "matched": _MATCHED_DIFF,
            "reason": summary,
            "summary": summary,
            "orgStd": org_std,
            "rptStd": [],
        }
        return RptStandardAuditOutput(originStdAudit=_dump(payload, _LABEL_STD), originJudgAudit=_dump(judg_payload, _LABEL_JUDG))

    # 原始记录未解析出标准、报告有：缺比对基准，不比对
    if not org_std:
        reason = "原始记录未解析出检测依据标准编号，无法与报告比对，需人工确认"
        logger.info("标准一致性审核：原始记录未解析到标准编号，结论待确认")
        payload = {
            "status": _STATUS_UNKNOWN,
            "matched": _MATCHED_UNKNOWN,
            "reason": reason,
            "summary": reason,
            "orgStd": [],
            "rptStd": rpt_std,
        }
        return RptStandardAuditOutput(originStdAudit=_dump(payload, _LABEL_STD), originJudgAudit=_dump(judg_payload, _LABEL_JUDG))

    # 两侧都有标准：调用大模型做一致性比对（编号集合比对兜底，防止模型幻觉/失败）
    up_params: Dict[str, Any] = {
        "rptStdData": "、".join(rpt_std),
        "orgStdData": "、".join(org_std),
        "rptJudgData": rpt_judg or "无",
        "orgJudgData": org_judg or "无",
    }
    result: Dict[str, Any] = {}
    try:
        raw: Any = call_review_llm(ctx, config, up_params)
        if isinstance(raw, dict):
            result = raw
    except Exception as exc:
        logger.exception("标准一致性审核调用大模型失败，回退为编号集合比对")

    matched: str = _normalize_matched(result.get("matched"))
    if matched == _MATCHED_UNKNOWN:
        matched = _MATCHED_SAME if _same_standards(org_std, rpt_std) else _MATCHED_DIFF

    status: str = _STATUS_PASS if matched == _MATCHED_SAME else _STATUS_FAIL
    summary_text: str = str(result.get("summary", "") or "").strip()
    if not summary_text:
        if status == _STATUS_PASS:
            summary_text = "原始记录与报告检测依据标准一致"
        else:
            diff_note: str = _diff_standards(org_std, rpt_std)
            summary_text = "原始记录与报告检测依据标准不一致" + (f"（{diff_note}）" if diff_note else "")

    payload = {
        "status": status,
        "matched": matched,
        "reason": summary_text if status == _STATUS_UNKNOWN else "",
        "summary": summary_text,
        "orgStd": org_std,
        "rptStd": rpt_std,
    }
    logger.info(f"标准一致性审核完成: status={status}, matched={matched}")
    return RptStandardAuditOutput(originStdAudit=_dump(payload, _LABEL_STD), originJudgAudit=_dump(judg_payload, _LABEL_JUDG))

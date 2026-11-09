"""原始记录标准一致性审核节点：逐份比对报告与每一份原始记录的标准是否一致，输出 originStdAudit / originJudgAudit JSON（按文件分组）

设计约束（业务口径）：
- 只消费报告结构化数据（合并视图）与 originBaseData 中各份原始记录的结构化数据；
- 每一份原始记录单独与报告比对，结论不跨文件合并，按文件分组（fileItem）输出；
- 只要能拿到两侧标准即只做「一致性比对」，不做标准废止/版本新旧/适配性判断；
- 数据缺失（任一侧解析不到标准）时不做比对，该份结论输出「待确认」并说明原因。
"""
import json
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.nodes._file_item import build_grouped_result
from graphs.nodes._llm_helper import call_review_llm
from graphs.state import OriginBaseDataItem, RptStandardAuditInput, RptStandardAuditOutput
from tools.std_basis import basis_equal, judg_basis, normalize_code

logger = logging.getLogger(__name__)

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
# 数据取不到 / 无法比对：统一输出「待确认」，不判不合规
_STATUS_UNKNOWN: str = "待确认"

# 判定依据一致性三态结论，与下游（summary_audit）约定保持一致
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


def _standards_of(data: Dict[str, Any]) -> List[str]:
    """某一份数据的检测依据标准编号（仅取结构化 detectionStandards）"""
    if not isinstance(data, dict):
        return []
    return _dedup(_std_list(data.get("detectionStandards")))


def _report_standards(report_data: Dict[str, Any]) -> List[str]:
    """报告侧检测依据标准编号列表（兼容字符串数组与对象数组，供外部/测试复用）"""
    return _standards_of(report_data)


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


def _judg_payload(rpt_judg: str, org_judg: str) -> Dict[str, Any]:
    """判定依据标准一致性：只比对两侧提取出的判定依据标准，缺任一侧即无法判定"""
    if not rpt_judg and not org_judg:
        reason: str = "报告与原始记录均未解析出判定依据标准，无法比对，需人工确认"
        return {
            "itemStatus": _JUDG_UNKNOWN,
            "status": _JUDG_UNKNOWN,
            "matched": _MATCHED_UNKNOWN,
            "orgJudg": "",
            "rptJudg": "",
            "summary": reason,
        }
    if not rpt_judg:
        return {
            "itemStatus": _JUDG_UNKNOWN,
            "status": _JUDG_UNKNOWN,
            "matched": _MATCHED_UNKNOWN,
            "orgJudg": org_judg,
            "rptJudg": "",
            "summary": "报告未解析出判定依据标准，无法与原始记录比对，需人工确认",
        }
    if not org_judg:
        return {
            "itemStatus": _JUDG_UNKNOWN,
            "status": _JUDG_UNKNOWN,
            "matched": _MATCHED_UNKNOWN,
            "orgJudg": "",
            "rptJudg": rpt_judg,
            "summary": "该份原始记录未解析出判定依据标准，无法与报告比对，需人工确认",
        }

    same: bool
    note: str
    same, note = basis_equal(org_judg, rpt_judg)
    status: str = _JUDG_PASS if same else _JUDG_FAIL
    return {
        "itemStatus": status,
        "status": status,
        "matched": _MATCHED_SAME if same else _MATCHED_DIFF,
        "orgJudg": org_judg,
        "rptJudg": rpt_judg,
        "summary": note,
    }


def _std_payload_single(
    ctx: Context,
    config: RunnableConfig,
    rpt_std: List[str],
    rpt_judg: str,
    file_data: Dict[str, Any],
) -> Dict[str, Any]:
    """对单份原始记录做检测依据标准一致性比对"""
    org_std: List[str] = _standards_of(file_data)
    org_judg: str = judg_basis(file_data, "")

    if not rpt_std and not org_std:
        reason: str = "报告与该份原始记录均未解析出检测依据标准编号（未提供或解析失败），无法比对，需人工确认"
        return {
            "itemStatus": _STATUS_UNKNOWN,
            "status": _STATUS_UNKNOWN,
            "matched": _MATCHED_UNKNOWN,
            "reason": reason,
            "summary": reason,
            "orgStd": [],
            "rptStd": [],
        }

    if not rpt_std:
        summary_report_absent: str = "报告未标注检测依据标准编号，与该份原始记录不一致"
        return {
            "itemStatus": _STATUS_FAIL,
            "status": _STATUS_FAIL,
            "matched": _MATCHED_DIFF,
            "reason": summary_report_absent,
            "summary": summary_report_absent,
            "orgStd": org_std,
            "rptStd": [],
        }

    if not org_std:
        reason_org_absent: str = "该份原始记录未解析出检测依据标准编号，无法与报告比对，需人工确认"
        return {
            "itemStatus": _STATUS_UNKNOWN,
            "status": _STATUS_UNKNOWN,
            "matched": _MATCHED_UNKNOWN,
            "reason": reason_org_absent,
            "summary": reason_org_absent,
            "orgStd": [],
            "rptStd": rpt_std,
        }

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
    except Exception:  # noqa: BLE001 - 单份失败回退为集合比对
        logger.exception("标准一致性审核调用大模型失败，回退为编号集合比对")

    matched: str = _normalize_matched(result.get("matched"))
    if matched == _MATCHED_UNKNOWN:
        matched = _MATCHED_SAME if _same_standards(org_std, rpt_std) else _MATCHED_DIFF

    status: str = _STATUS_PASS if matched == _MATCHED_SAME else _STATUS_FAIL
    summary_text: str = str(result.get("summary", "") or "").strip()
    if not summary_text:
        if status == _STATUS_PASS:
            summary_text = "该份原始记录与报告检测依据标准一致"
        else:
            diff_note: str = _diff_standards(org_std, rpt_std)
            summary_text = "该份原始记录与报告检测依据标准不一致" + (f"（{diff_note}）" if diff_note else "")

    return {
        "itemStatus": status,
        "status": status,
        "matched": matched,
        "reason": "",
        "summary": summary_text,
        "orgStd": org_std,
        "rptStd": rpt_std,
    }


def rpt_standard_audit_node(
    state: RptStandardAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptStandardAuditOutput:
    """
    title: 原始记录标准一致性审核
    desc: 对 originBaseData 中每一份原始记录文件分别与报告比对检测依据标准（detectionStandards）与判定依据标准（judgStandards）是否一致，结果不跨文件合并，按文件分组输出：originStdAudit（label=原始记录检测标准一致性审核）、originJudgAudit（label=原始记录判定标准一致性审核），两者均为 JSON 字符串，含 status（各份最差）与 fileItem[{fileIndex,fileName,itemStatus,matched,orgStd/rptStd 或 orgJudg/rptJudg,summary}]；不做标准废止、版本新旧、适配性判断；任一侧未解析出标准时该份输出待确认；报告未标注而该份原始记录有标准时判不通过
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    rpt_std: List[str] = _standards_of(report_data)
    rpt_judg: str = judg_basis(report_data, "")

    items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not items:
        reason: str = "未提供原始记录结构化数据（未上传原始记录或解析失败），无法比对标准，需人工确认"
        logger.info("标准一致性审核：未提供原始记录数据，结论待确认")
        std_absent: Dict[str, Any] = {
            "label": _LABEL_STD,
            "status": _STATUS_UNKNOWN,
            "reason": reason,
            "fileItem": [],
        }
        judg_absent: Dict[str, Any] = {
            "label": _LABEL_JUDG,
            "status": _JUDG_UNKNOWN,
            "reason": reason,
            "fileItem": [],
        }
        return RptStandardAuditOutput(
            originStdAudit=json.dumps(std_absent, ensure_ascii=False),
            originJudgAudit=json.dumps(judg_absent, ensure_ascii=False),
        )

    std_items: List[Dict[str, Any]] = []
    judg_items: List[Dict[str, Any]] = []
    for item in items:
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        std_conclusion: Dict[str, Any] = _std_payload_single(ctx, config, rpt_std, rpt_judg, file_data)
        judg_conclusion: Dict[str, Any] = _judg_payload(rpt_judg, judg_basis(file_data, ""))
        std_conclusion["fileIndex"] = item.fileIndex
        std_conclusion["fileName"] = item.fileName
        judg_conclusion["fileIndex"] = item.fileIndex
        judg_conclusion["fileName"] = item.fileName
        std_items.append(std_conclusion)
        judg_items.append(judg_conclusion)

    logger.info(
        "标准一致性审核完成：共 %d 份，检测依据 %s，判定依据 %s",
        len(items),
        [row.get("itemStatus") for row in std_items],
        [row.get("itemStatus") for row in judg_items],
    )
    return RptStandardAuditOutput(
        originStdAudit=build_grouped_result(_LABEL_STD, std_items),
        originJudgAudit=build_grouped_result(_LABEL_JUDG, judg_items),
    )

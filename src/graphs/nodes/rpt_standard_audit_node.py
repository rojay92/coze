"""原始记录标准一致性审核节点（报告侧）：调用大模型审核报告中的检测依据标准，输出 rptStdAudit JSON"""
import json
import logging
import re
from typing import Any, Dict, List, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import RptStandardAuditInput, RptStandardAuditOutput
from graphs.nodes._doc_text_cache import read_doc_text
from graphs.nodes._llm_helper import call_review_llm
from tools.std_basis import NO_ORIGIN_TEXT, basis_equal, extract_std_codes, judg_basis

logger = logging.getLogger(__name__)

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
# 数据取不到 / 无法判定：统一输出「待确认」，不判不合规
_STATUS_UNKNOWN: str = "待确认"

# 判定依据审核（rptJudgAudit）三态结论，与需求约定的枚举一致
_JUDG_PASS: str = "通过"
_JUDG_FAIL: str = "不通过"
_JUDG_UNKNOWN: str = "无法判定"

_ADAPT_OK: str = "适配"
_ADAPT_BAD: str = "不适配"
_ADAPT_UNKNOWN: str = "无法判定"
_VALID_OK: str = "有效"
_VALID_EXPIRED: str = "已作废"

_MATCHED_SAME: str = "一致"
_MATCHED_DIFF: str = "不一致"
_MATCHED_UNKNOWN: str = "无法判定"

# 报告全文中检测依据标准的兜底正则
_STD_PATTERN = re.compile(
    r"((?:GB|GB/T|JGJ|JGJ/T|JTG|JTG/T|CECS|JC|JC/T|CJ|CJ/T|SL|TB|YB|HG|SN|DB|DBJ)"
    r"\s*[/A-Z]*\s*\d+(?:\.\d+)*\s*[-—–－]\s*\d{4})",
    re.IGNORECASE,
)


_CODE_KEYS: List[str] = ["编号", "标准编号", "标准号", "stdCode", "code"]
_STATUS_KEYS: List[str] = ["状态", "标准状态", "stdStatus", "status", "时效性"]
_REPLACE_KEYS: List[str] = ["替代", "替代标准", "被替代", "replace", "replaceStd"]

# 已知标准版本更新兜底表：标准号前缀 -> 现行有效版本
# 仅作为 LIMS 数据缺失时的兜底，可持续补充高频标准
_KNOWN_VERSION_UPDATES: Dict[str, str] = {
    "GB/T50344": "GB/T 50344-2019",
}


def _first_value(record: Dict[str, Any], keys: List[str]) -> str:
    """从记录中按候选键取首个非空字符串"""
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)):
            return str(value)
    return ""


def _std_base(code: str) -> str:
    """提取标准号前缀（不含年份），如 GB/T 50344-2004 -> GB/T50344"""
    text = _normalize_code(code)
    match = re.match(r"^([A-Z]+(?:/[A-Z]+)?\d+)-\d{4}$", text)
    return match.group(1) if match else ""


def _std_year(code: str) -> str:
    """提取标准年份，如 GB/T 50344-2004 -> 2004"""
    text = _normalize_code(code)
    match = re.search(r"-(\d{4})$", text)
    return match.group(1) if match else ""


def _lims_standard_lines(standards: Any) -> List[str]:
    """把 LIMS 标准记录整理为可读文本行"""
    lines: List[str] = []
    if not isinstance(standards, list):
        return lines
    for idx, raw in enumerate(standards, start=1):
        if not isinstance(raw, dict):
            continue
        code = _first_value(raw, _CODE_KEYS)
        status = _first_value(raw, _STATUS_KEYS)
        replace = _first_value(raw, _REPLACE_KEYS)
        if not code:
            continue
        parts: List[str] = [f"{idx}. 标准编号：{code}"]
        if status:
            parts.append(f"状态：{status}")
        if replace:
            parts.append(f"替代标准：{replace}")
        lines.append("；".join(parts))
    return lines


def _version_notes(rpt_std: List[str], lims_standards: Any) -> List[str]:
    """核对报告引用标准版本，返回版本错误说明列表"""
    notes: List[str] = []
    rpt_map: Dict[str, str] = {_normalize_code(code): code for code in rpt_std}
    lims_map: Dict[str, Dict[str, Any]] = {}
    if isinstance(lims_standards, list):
        for raw in lims_standards:
            if not isinstance(raw, dict):
                continue
            code = _first_value(raw, _CODE_KEYS)
            if code:
                lims_map[_normalize_code(code)] = raw

    flagged_bases: set = set()
    for norm_code, raw_code in rpt_map.items():
        base = _std_base(raw_code)
        # 1) LIMS 明确状态为废止/作废/失效
        record = lims_map.get(norm_code)
        if isinstance(record, dict):
            status = _first_value(record, _STATUS_KEYS)
            replace = _first_value(record, _REPLACE_KEYS)
            if status and any(key in status for key in ("废止", "作废", "失效")):
                notes.append(f"报告引用标准 {raw_code}，LIMS 标准状态为“{status}”")
                if base:
                    flagged_bases.add(base)
            if replace and _normalize_code(replace) != norm_code:
                notes.append(f"报告引用标准 {raw_code}，LIMS 显示已被 {replace} 替代")
                if base:
                    flagged_bases.add(base)

        # 2) 已知版本更新兜底（同一标准号已被 LIMS 标错时不再重复）
        if base and base in flagged_bases:
            continue
        current = _KNOWN_VERSION_UPDATES.get(base)
        if current:
            current_year = _std_year(current)
            report_year = _std_year(raw_code)
            if current_year and report_year and report_year < current_year:
                note = f"报告引用标准 {raw_code} 为旧版本，现行有效版本为 {current}"
                if note not in notes:
                    notes.append(note)

    # 去重并保持顺序
    seen: set = set()
    unique: List[str] = []
    for note in notes:
        if note not in seen:
            seen.add(note)
            unique.append(note)
    return unique


def _version_details(notes: List[str], rpt_std: List[str], report_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把版本错误说明转换为全量模式 details 结构"""
    details: List[Dict[str, Any]] = []
    sample = str(report_data.get("sampleNo", "") or "").strip()
    test_item = str(report_data.get("testName", "") or "").strip()
    for note in notes:
        details.append(
            {
                "sample": sample or "未提供",
                "testItem": test_item or "未提供",
                "rptResult": "、".join(rpt_std) if rpt_std else note,
                "match": False,
                "note": note,
            }
        )
    return details


def _normalize_code(value: str) -> str:
    """归一化标准编号：去空白、统一破折号、大写"""
    text = str(value or "").strip().upper()
    text = re.sub(r"\s+", "", text)
    text = text.replace("—", "-").replace("–", "-").replace("－", "-")
    return text


def _std_list(value: Any) -> List[str]:
    """归一化为标准编号字符串列表"""
    result: List[str] = []
    if not isinstance(value, list):
        return result
    for item in value:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
        elif isinstance(item, dict):
            code = (
                item.get("code")
                or item.get("codeNo")
                or item.get("stdCode")
                or item.get("standard_code")
                or item.get("标准编号")
                or item.get("编号")
            )
            if isinstance(code, str) and code.strip():
                result.append(code.strip())
    return result


def _dedup(items: List[str]) -> List[str]:
    """按归一化结果去重，保留首次出现的原始写法"""
    seen: Dict[str, str] = {}
    for item in items:
        key = _normalize_code(item)
        if key and key not in seen:
            seen[key] = item
    return list(seen.values())


def _extract_std_from_text(text: str) -> List[str]:
    """从报告全文中兜底提取标准编号"""
    if not isinstance(text, str) or not text.strip():
        return []
    found: List[str] = [m.group(1).strip() for m in _STD_PATTERN.finditer(text)]
    return _dedup(found)


def _report_standards(report_data: Dict[str, Any], report_text: str) -> List[str]:
    """报告侧标准编号：结构化字段优先，全文正则兜底"""
    raw = report_data.get("detectionStandards")
    standards: List[str] = _dedup(_std_list(raw))
    if standards:
        return standards
    return _extract_std_from_text(report_text)


def _org_standards(std_audit: Dict[str, Any]) -> List[str]:
    """从原始记录标准审核结果中提取已识别标准"""
    review = std_audit.get("standard_review")
    if not isinstance(review, list):
        return []
    codes: List[str] = []
    for item in review:
        if isinstance(item, dict):
            code = str(item.get("standard_code", "") or "").strip()
            if code and code != "未提供":
                codes.append(code)
    return _dedup(codes)


def _file_valid(std_audit: Dict[str, Any]) -> str:
    """根据原始记录审核结论判断文件是否有效"""
    overall = str(std_audit.get("overall_summary", "") or "")
    if "无效原始记录" in overall:
        return "无效原始记录"
    return "有效"


def _normalize_status(value: Any, allow_unknown: bool) -> str:
    """归一化结论状态"""
    text = str(value or "").strip()
    if text in ("通过", "符合", "合格"):
        return _STATUS_PASS
    if text in ("不通过", "未通过", "不符合", "不合格"):
        return _STATUS_FAIL
    if allow_unknown:
        return _STATUS_UNKNOWN
    return _STATUS_FAIL


def _normalize_matched(value: Any) -> str:
    """归一化一致性结论"""
    text = str(value or "").strip()
    if text in ("一致", "是", "相同", "相符"):
        return _MATCHED_SAME
    if text in ("不一致", "否", "不同", "不符"):
        return _MATCHED_DIFF
    return _MATCHED_UNKNOWN


def _to_bool(value: Any) -> bool:
    """把模型返回的 match 归一化为布尔值"""
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    return text in ("true", "是", "符合", "通过", "1", "一致")


def _normalize_details(items: Any) -> List[Dict[str, Any]]:
    """归一化全量模式的 details 列表"""
    details: List[Dict[str, Any]] = []
    if not isinstance(items, list):
        return details
    for raw in items:
        if not isinstance(raw, dict):
            continue
        sample = str(raw.get("sample", "") or "").strip()
        test_item = str(raw.get("testItem", "") or "").strip()
        rpt_result = str(raw.get("rptResult", "") or "").strip()
        note = str(raw.get("note", "") or "").strip()
        matched = _to_bool(raw.get("match"))
        if not sample and not test_item and not note:
            continue
        details.append(
            {
                "sample": sample or "未提供",
                "testItem": test_item or "未提供",
                "rptResult": rpt_result or "未提供",
                "match": matched,
                "note": note or ("符合" if matched else "不符合"),
            }
        )
    return details


def _merge_details(primary: List[Dict[str, Any]], secondary: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """合并 details，按 note+rptResult 去重，保留先出现者"""
    merged: List[Dict[str, Any]] = []
    seen: set = set()
    for item in primary + secondary:
        key = (str(item.get("note", "")), str(item.get("rptResult", "")))
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged


def _apply_version_notes(
    payload: Dict[str, Any],
    version_notes: List[str],
    rpt_std: List[str],
    report_data: Dict[str, Any],
) -> Dict[str, Any]:
    """把标准版本错误合并进审核结果，版本错误直接判不通过"""
    if not version_notes:
        return payload
    payload["status"] = _STATUS_FAIL
    version_summary = "；".join(version_notes)
    existing = str(payload.get("summary", "") or "").strip()
    payload["summary"] = f"{existing}；{version_summary}" if existing else version_summary
    if "details" in payload:
        old_details = payload.get("details", [])
        if not isinstance(old_details, list):
            old_details = []
        flagged = {
            _normalize_code(code)
            for code in rpt_std
            if any(code in note for note in version_notes)
        }
        filtered = [
            item
            for item in old_details
            if not (
                item.get("match") is True
                and _normalize_code(str(item.get("rptResult", ""))) in flagged
            )
        ]
        payload["details"] = _merge_details(_version_details(version_notes, rpt_std, report_data), filtered)
    else:
        payload["versionIssues"] = version_notes
    return payload


def _dump(payload: Dict[str, Any]) -> str:
    """序列化为 JSON 字符串"""
    return json.dumps(payload, ensure_ascii=False)


def _full_mode_payload(report_data: Dict[str, Any], rpt_std: List[str], reason: str) -> Dict[str, Any]:
    """全量模式的兜底输出"""
    sample = str(report_data.get("sampleNo", "") or "").strip()
    test_item = str(report_data.get("testName", "") or "").strip()
    details: List[Dict[str, Any]] = [
        {
            "sample": sample or "未提供",
            "testItem": test_item or "未提供",
            "rptResult": f"报告采用标准 {code}",
            "match": True,
            "note": reason,
        }
        for code in rpt_std
    ]
    return {
        "status": _STATUS_PASS if not details else _STATUS_FAIL,
        "summary": reason,
        "details": details,
    }


def _has_origin_record(
    orginfiles: Any,
    std_audit: Dict[str, Any],
    org_data: Dict[str, Any],
    origin_text: str,
) -> bool:
    """判断是否存在原始记录文件（多来源交叉判断，避免单一信号缺失误判）"""
    if isinstance(orginfiles, list) and orginfiles:
        return True
    if isinstance(org_data, dict) and org_data:
        return True
    file_name: str = str(std_audit.get("file_name", "") or "").strip()
    if file_name and file_name != NO_ORIGIN_TEXT:
        return True
    return bool(str(origin_text or "").strip())


def _adapt_from_model(value: Any) -> str:
    """把模型返回的判定依据适配性归一为 适配/不适配/无法判定"""
    text: str = str(value or "").strip()
    if text in (_ADAPT_OK, "符合", "适用", "有效适配"):
        return _ADAPT_OK
    if text in (_ADAPT_BAD, "不符合", "不适用", "不适配标准"):
        return _ADAPT_BAD
    return _ADAPT_UNKNOWN


def _judg_from_model(result: Dict[str, Any]) -> str:
    """模型兜底给出的报告判定依据（正则未命中时使用），统一为「；」连接"""
    raw: Any = result.get("rptJudg") if isinstance(result, dict) else None
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, list):
        items: List[str] = [
            re.sub(r"\s+", " ", str(item or "").strip()) for item in raw if str(item or "").strip()
        ]
        return "；".join(dict.fromkeys(items))
    return ""


def _judg_unknown(rpt_judg: str, org_judg: str, summary: str, has_origin: bool) -> Dict[str, Any]:
    """判定依据「无法判定」结构的兜底构造"""
    return {
        "status": _JUDG_UNKNOWN,
        "matched": _JUDG_UNKNOWN,
        "orgJudg": org_judg if has_origin else NO_ORIGIN_TEXT,
        "rptJudg": rpt_judg,
        "summary": summary,
    }


def _build_judg_audit(
    rpt_judg: str,
    org_judg: str,
    has_origin: bool,
    adapt: str = "",
    version_notes: Optional[List[str]] = None,
    ledger_reason: str = "",
) -> Dict[str, Any]:
    """构造 rptJudgAudit：有原始记录做一致性比对，无原始记录做适配性/有效性判定"""
    notes: List[str] = list(version_notes or [])

    if not has_origin:
        if not rpt_judg:
            return _judg_unknown(
                rpt_judg, org_judg, "报告未标注判定依据（未解析到判定依据标准），无法判定", has_origin
            )
        if ledger_reason:
            return _judg_unknown(
                rpt_judg,
                org_judg,
                f"{ledger_reason}，无法判断判定依据的适配性与有效性，需人工确认",
                has_origin,
            )
        adapt_text: str = _adapt_from_model(adapt)
        if notes:
            matched_expired: str = (
                f"{adapt_text}｜{_VALID_EXPIRED}" if adapt_text != _ADAPT_UNKNOWN else _JUDG_UNKNOWN
            )
            return {
                "status": _JUDG_FAIL,
                "matched": matched_expired,
                "orgJudg": NO_ORIGIN_TEXT,
                "rptJudg": rpt_judg,
                "summary": f"报告判定依据 {rpt_judg} 已作废或被替代：{'；'.join(notes)}",
            }
        if adapt_text == _ADAPT_UNKNOWN:
            return _judg_unknown(
                rpt_judg,
                org_judg,
                "报告判定依据的适配性无法判定（标准台账适用性信息不足或模型未给出结论），需人工确认",
                has_origin,
            )
        matched_valid: str = f"{adapt_text}｜{_VALID_OK}"
        if adapt_text == _ADAPT_OK:
            return {
                "status": _JUDG_PASS,
                "matched": matched_valid,
                "orgJudg": NO_ORIGIN_TEXT,
                "rptJudg": rpt_judg,
                "summary": f"报告判定依据 {rpt_judg} 现行有效且与检测项目适配",
            }
        return {
            "status": _JUDG_FAIL,
            "matched": matched_valid,
            "orgJudg": NO_ORIGIN_TEXT,
            "rptJudg": rpt_judg,
            "summary": f"报告判定依据 {rpt_judg} 现行有效，但与检测项目/样品类型不适配",
        }

    if not rpt_judg or not org_judg:
        missing: str = "报告" if not rpt_judg else "原始记录"
        return _judg_unknown(
            rpt_judg, org_judg, f"{missing}未抽取到判定依据，无法比对，需人工确认", has_origin
        )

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
    desc: 调用大模型审核报告中的检测依据标准；原始记录已有标准审核结论时只判断两侧标准是否一致，否则判断标准是否废止/即将废止及是否适配样品类型，输出 rptStdAudit JSON；两侧均无标准编号、LIMS 标准台账取不到或模型无法判定时不进行审核，结论输出待确认并说明原因（reason）；报告自身未标注标准编号仍判不合规
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    report_text: str = read_doc_text(state.reportText)
    std_audit: Dict[str, Any] = {}
    if isinstance(state.StdAudit, str) and state.StdAudit.strip().startswith("{"):
        try:
            parsed = json.loads(state.StdAudit)
            if isinstance(parsed, dict):
                std_audit = parsed
        except json.JSONDecodeError:
            logger.warning("StdAudit 非合法 JSON，按无原始记录标准数据处理")

    rpt_std: List[str] = _report_standards(report_data, report_text)
    org_std: List[str] = _org_standards(std_audit)
    lims_std: Any = state.limsStandardData.get("standards", []) if isinstance(state.limsStandardData, dict) else []
    lims_lines: List[str] = _lims_standard_lines(lims_std)
    version_notes: List[str] = _version_notes(rpt_std, lims_std)

    # ---- 判定依据（rptJudgAudit）：与检测依据审核并行计算，结论互相独立 ----
    org_data: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}
    origin_text: str = "\n".join([read_doc_text(item) for item in (state.originTexts or [])])
    has_origin: bool = _has_origin_record(state.orginfiles, std_audit, org_data, origin_text)
    rpt_judg: str = judg_basis(report_data, report_text)
    org_judg: str = judg_basis(org_data, origin_text) if has_origin else ""
    judg_version_notes: List[str] = (
        [] if has_origin else _version_notes(extract_std_codes(rpt_judg), lims_std)
    )
    judg_payload: Dict[str, Any] = _build_judg_audit(
        rpt_judg, org_judg, has_origin, "", judg_version_notes
    )

    if not rpt_std and not org_std:
        # 两侧都无法获取标准编号：属于数据取不到，不进行审核，结论为待确认
        reason_no_std: str = "报告与原始记录均未解析出检测依据标准编号（未提供或解析失败），无法审核检测标准，需人工确认"
        payload = {
            "status": _STATUS_UNKNOWN,
            "reason": reason_no_std,
            "summary": reason_no_std,
            "details": [],
        }
        logger.info("报告标准审核：两侧均未解析到标准编号，结论待确认（不进行审核）")
        judg_payload = _build_judg_audit(
            rpt_judg, org_judg, has_origin, "", judg_version_notes, reason_no_std
        )
        return RptStandardAuditOutput(rptStdAudit=_dump(payload), rptJudgAudit=_dump(judg_payload))

    if not rpt_std and org_std:
        # 原始记录有标准、报告未标注：属于报告内容缺陷，仍判不合规
        reason_rpt_missing: str = "报告未标注检测依据标准编号，与原始记录不一致"
        payload = {
            "status": _STATUS_FAIL,
            "matched": _MATCHED_DIFF,
            "orgStd": org_std,
            "rptStd": rpt_std,
            "summary": reason_rpt_missing,
        }
        logger.info("报告标准审核：报告未标注标准编号，判定不合规")
        return RptStandardAuditOutput(rptStdAudit=_dump(payload), rptJudgAudit=_dump(judg_payload))

    lims_state: str = ""
    lims_message: str = ""
    if isinstance(state.limsStandardStatus, dict):
        lims_state = str(state.limsStandardStatus.get("status", "") or "").strip()
        lims_message = str(state.limsStandardStatus.get("message", "") or "").strip()
    if not org_std and (not lims_lines or lims_state == "error"):
        # 无原始记录标准可比对，且 LIMS 台账取不到：无法判断现行/废止，不进行审核
        reason_no_ledger: str = f"{lims_message or 'LIMS 标准台账未返回数据（接口失败或台账未维护）'}，无法判断标准现行/废止与适配性，本次不进行标准审核，需人工确认"
        payload = {
            "status": _STATUS_UNKNOWN,
            "reason": reason_no_ledger,
            "summary": reason_no_ledger,
            "details": [],
        }
        logger.info("报告标准审核：LIMS 标准台账未取到数据，结论待确认（不进行审核）")
        judg_payload = _build_judg_audit(
            rpt_judg, org_judg, has_origin, "", judg_version_notes, reason_no_ledger
        )
        return RptStandardAuditOutput(rptStdAudit=_dump(payload), rptJudgAudit=_dump(judg_payload))

    ly_name = str(state.lyName or "").strip()
    test_name = str(state.testName or "").strip()
    sample_no = str(report_data.get("sampleNo", "") or "").strip()
    test_info = (
        f"领域：{ly_name or '未提供'}；检测项目：{test_name or '未提供'}；"
        f"样品编号：{sample_no or '未提供'}"
    )
    up_params: Dict[str, Any] = {
        "orgStdData": "、".join(org_std) if org_std else "无",
        "rptStdData": "、".join(rpt_std) if rpt_std else "无",
        "limsStdData": "\n".join(lims_lines) if lims_lines else "无",
        "fileValid": _file_valid(std_audit),
        "testInfo": test_info,
        "hasOrigin": "是" if has_origin else "否",
        "rptJudgData": rpt_judg or "无",
        "orgJudgData": org_judg or "无",
    }

    try:
        result = call_review_llm(ctx, config, up_params)
    except Exception as exc:
        logger.exception("报告标准审核调用大模型失败")
        if org_std:
            payload = {
                "status": _STATUS_UNKNOWN,
                "matched": _MATCHED_UNKNOWN,
                "orgStd": org_std,
                "rptStd": rpt_std,
                "reason": f"报告标准审核调用大模型失败：{exc}，需人工复核",
                "summary": f"报告标准审核调用大模型失败：{exc}",
            }
        else:
            payload = _full_mode_payload(report_data, rpt_std, f"报告标准审核调用大模型失败：{exc}")
        payload = _apply_version_notes(payload, version_notes, rpt_std, report_data)
        judg_payload = _build_judg_audit(
            rpt_judg,
            org_judg,
            has_origin,
            "",
            judg_version_notes,
            f"报告判定依据审核调用大模型失败：{exc}",
        )
        return RptStandardAuditOutput(rptStdAudit=_dump(payload), rptJudgAudit=_dump(judg_payload))

    if org_std:
        org_from_model = _std_list(result.get("orgStd")) or org_std
        rpt_from_model = _std_list(result.get("rptStd")) or rpt_std
        matched = _normalize_matched(result.get("matched"))
        if matched == _MATCHED_UNKNOWN:
            same = {_normalize_code(c) for c in org_from_model} == {_normalize_code(c) for c in rpt_from_model}
            matched = _MATCHED_SAME if same else _MATCHED_DIFF
        status = _normalize_status(result.get("status"), allow_unknown=True)
        if status == _STATUS_UNKNOWN:
            status = _STATUS_PASS if matched == _MATCHED_SAME else _STATUS_FAIL
        if matched == _MATCHED_SAME:
            status = _STATUS_PASS
        elif matched == _MATCHED_DIFF:
            status = _STATUS_FAIL
        summary = str(result.get("summary", "") or "").strip()
        if not summary:
            summary = (
                "原始记录与报告检测标准一致"
                if matched == _MATCHED_SAME
                else "原始记录与报告检测标准不一致"
            )
        payload = {
            "status": status,
            "reason": summary if status == _STATUS_UNKNOWN else "",
            "matched": matched,
            "orgStd": org_from_model,
            "rptStd": rpt_from_model,
            "summary": summary,
        }
        payload = _apply_version_notes(payload, version_notes, rpt_std, report_data)
        logger.info(f"报告标准审核（一致性模式）完成: status={payload.get('status')}, matched={matched}")
        rpt_judg = rpt_judg or _judg_from_model(result)
        judg_payload = _build_judg_audit(
            rpt_judg, org_judg, has_origin, result.get("judgMatched"), judg_version_notes
        )
        return RptStandardAuditOutput(rptStdAudit=_dump(payload), rptJudgAudit=_dump(judg_payload))

    details = _normalize_details(result.get("details"))
    status = _normalize_status(result.get("status"), allow_unknown=False)
    summary = str(result.get("summary", "") or "").strip()
    if details:
        status = _STATUS_PASS if all(d.get("match") is True for d in details) else _STATUS_FAIL
    if not summary:
        summary = "报告检测标准全部现行有效且适配" if status == _STATUS_PASS else "报告存在不可用或不适配的检测标准"
    payload = {
        "status": status,
        "reason": summary if status == _STATUS_UNKNOWN else "",
        "summary": summary,
        "details": details,
    }
    payload = _apply_version_notes(payload, version_notes, rpt_std, report_data)
    logger.info(f"报告标准审核（全量模式）完成: status={payload.get('status')}, 明细数={len(payload.get('details', []))}")
    rpt_judg = rpt_judg or _judg_from_model(result)
    judg_payload = _build_judg_audit(
        rpt_judg, org_judg, has_origin, result.get("judgMatched"), judg_version_notes
    )
    return RptStandardAuditOutput(rptStdAudit=_dump(payload), rptJudgAudit=_dump(judg_payload))

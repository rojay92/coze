"""标准规范审核节点（报告侧）：调用大模型审核报告中的检测依据标准，输出 rptStdAudit JSON"""
import json
import logging
import re
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import RptStandardAuditInput, RptStandardAuditOutput
from graphs.nodes._llm_helper import call_review_llm

logger = logging.getLogger(__name__)

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_STATUS_UNKNOWN: str = "无法判定"

_MATCHED_SAME: str = "一致"
_MATCHED_DIFF: str = "不一致"
_MATCHED_UNKNOWN: str = "无法判定"

# 报告全文中检测依据标准的兜底正则
_STD_PATTERN = re.compile(
    r"((?:GB|GB/T|JGJ|JGJ/T|JTG|JTG/T|CECS|JC|JC/T|CJ|CJ/T|SL|TB|YB|HG|SN|DB|DBJ)"
    r"\s*[/A-Z]*\s*\d+(?:\.\d+)*\s*[-—–－]\s*\d{4})",
    re.IGNORECASE,
)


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
            code = item.get("standard_code") or item.get("标准编号") or item.get("编号")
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


def rpt_standard_audit_node(
    state: RptStandardAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptStandardAuditOutput:
    """
    title: 标准规范审核（报告）
    desc: 调用大模型审核报告中的检测依据标准；原始记录已有标准审核结论时只判断两侧标准是否一致，否则判断标准是否废止/即将废止及是否适配样品类型，输出 rptStdAudit JSON
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    report_text = state.reportText if isinstance(state.reportText, str) else ""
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

    if not rpt_std and not org_std:
        payload = {
            "status": _STATUS_FAIL,
            "summary": "报告未解析出检测依据标准，无法进行标准规范审核",
            "details": [],
        }
        logger.info("报告标准审核：两侧均未解析到标准编号")
        return RptStandardAuditOutput(rptStdAudit=_dump(payload))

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
        "fileValid": _file_valid(std_audit),
        "testInfo": test_info,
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
                "summary": f"报告标准审核调用大模型失败：{exc}",
            }
        else:
            payload = _full_mode_payload(report_data, rpt_std, f"报告标准审核调用大模型失败：{exc}")
        return RptStandardAuditOutput(rptStdAudit=_dump(payload))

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
            "matched": matched,
            "orgStd": org_from_model,
            "rptStd": rpt_from_model,
            "summary": summary,
        }
        logger.info(f"报告标准审核（一致性模式）完成: status={status}, matched={matched}")
        return RptStandardAuditOutput(rptStdAudit=_dump(payload))

    details = _normalize_details(result.get("details"))
    status = _normalize_status(result.get("status"), allow_unknown=False)
    summary = str(result.get("summary", "") or "").strip()
    if details:
        status = _STATUS_PASS if all(d.get("match") is True for d in details) else _STATUS_FAIL
    if not summary:
        summary = "报告检测标准全部现行有效且适配" if status == _STATUS_PASS else "报告存在不可用或不适配的检测标准"
    payload = {"status": status, "summary": summary, "details": details}
    logger.info(f"报告标准审核（全量模式）完成: status={status}, 明细数={len(details)}")
    return RptStandardAuditOutput(rptStdAudit=_dump(payload))

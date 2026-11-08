"""报告标准数据组装节点（原「标准有效性审核」，原始记录侧）：调用大模型判断标准有效性、适配性，输出 rptStdAudit JSON"""
import json
import logging
import os
from typing import Any, Dict, List
from urllib.parse import unquote, urlparse

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import StandardAuditInput, StandardAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._doc_text_cache import read_doc_texts
from graphs.nodes._audit_utils import origin_text_available

logger = logging.getLogger(__name__)

# LIMS 标准记录中可能出现的字段名
_CODE_KEYS: List[str] = ["编号", "标准编号", "标准号", "stdCode", "code"]
_NAME_KEYS: List[str] = ["名称", "标准名称", "stdName", "name"]
_STATUS_KEYS: List[str] = ["状态", "标准状态", "stdStatus", "status", "时效性"]
_REPLACE_KEYS: List[str] = ["替代", "替代标准", "被替代", "replace", "replaceStd"]
_SCOPE_KEYS: List[str] = ["适用范围", "适用项目", "适用产品", "适用领域", "scope"]

# 送入模型的文件正文上限（字符）
_MAX_FILE_CHARS: int = 6000

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_LABEL: str = "标准有效性审核"
_STATUS_PENDING: str = "待确认"


def _first_value(record: Dict[str, Any], keys: List[str]) -> str:
    """从记录中按候选键取首个非空字符串"""
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)):
            return str(value)
    return ""


def _file_name_of(url: str) -> str:
    """从文件 URL 中解析文件名"""
    if not isinstance(url, str) or not url.strip():
        return ""
    path = urlparse(url).path
    name = os.path.basename(path)
    return unquote(name) if name else ""


def _origin_file_names(urls: List[str]) -> str:
    """拼接原始记录文件名"""
    names: List[str] = [n for n in (_file_name_of(u) for u in urls) if n]
    return "、".join(names)


def _lims_standard_lines(standards: Any) -> List[str]:
    """把 LIMS 标准记录整理为可读文本行"""
    lines: List[str] = []
    if not isinstance(standards, list):
        return lines
    for idx, raw in enumerate(standards, start=1):
        if not isinstance(raw, dict):
            continue
        code = _first_value(raw, _CODE_KEYS)
        name = _first_value(raw, _NAME_KEYS)
        status = _first_value(raw, _STATUS_KEYS)
        replace = _first_value(raw, _REPLACE_KEYS)
        scope = _first_value(raw, _SCOPE_KEYS)
        parts: List[str] = [f"{idx}. 标准编号：{code or '未提供'}"]
        if name:
            parts.append(f"名称：{name}")
        if status:
            parts.append(f"状态：{status}")
        if replace:
            parts.append(f"替代标准：{replace}")
        if scope:
            parts.append(f"适用范围：{scope}")
        lines.append("；".join(parts))
    return lines


def _join_texts(texts: Any) -> str:
    """拼接原始记录全文"""
    if not isinstance(texts, list):
        return ""
    parts: List[str] = [t for t in read_doc_texts(texts) if t.strip()]
    return "\n".join(parts)


def _build_output(
    standards_lines: List[str],
    file_names: str,
    file_text: str,
    ly_name: str,
    test_name: str,
    sample_no: str,
) -> str:
    """组装用户提示词 {{output}} 的内容"""
    std_block = "\n".join(standards_lines) if standards_lines else "无"
    sample_block = (
        f"文件：{file_names or '未提供'}；领域：{ly_name or '未提供'}；"
        f"检测项目：{test_name or '未提供'}；样品编号：{sample_no or '未提供'}"
    )
    text_block = file_text[:_MAX_FILE_CHARS] if file_text else "未提供"
    return (
        f"【原始记录标准数据】\n{std_block}\n\n"
        f"【原始记录文件信息】\n{sample_block}\n\n"
        f"【原始记录文件内容】\n{text_block}"
    )


def _normalize_status(value: Any) -> str:
    """归一化整体结论：通过/不通过/需确认"""
    text = str(value or "").strip()
    if text in ("通过", "符合", "合格"):
        return _STATUS_PASS
    if text in ("不通过", "未通过", "不符合", "不合格"):
        return _STATUS_FAIL
    if "无效原始记录" in text:
        return _STATUS_PENDING
    return _STATUS_PENDING


def _normalize_review(items: Any) -> List[Dict[str, str]]:
    """归一化 standard_review 列表"""
    review: List[Dict[str, str]] = []
    if not isinstance(items, list):
        return review
    for raw in items:
        if not isinstance(raw, dict):
            continue
        code = str(raw.get("standard_code", "") or "").strip()
        status = str(raw.get("orgStd_status", "") or "").strip()
        match = str(raw.get("orgStd_match", "") or "").strip()
        summary = str(raw.get("summary", "") or "").strip()
        if not code and not summary:
            continue
        review.append(
            {
                "standard_code": code or "未提供",
                "orgStd_status": status or "无法确认",
                "orgStd_match": match or "无法确认",
                "summary": summary or "未提供说明",
            }
        )
    return review


def _dump(payload: Dict[str, Any]) -> str:
    """序列化为 JSON 字符串，并统一注入 label=标准有效性审核"""
    payload.setdefault("label", _LABEL)
    return json.dumps(payload, ensure_ascii=False)


def _skip_payload(file_names: str, reason: str) -> str:
    """数据取不到、不进行审核时的输出：结论为待确认并说明原因（不判不合规）"""
    return _dump(
        {
            "file_name": file_names,
            "status": _STATUS_PENDING,
            "reason": reason,
            "standard_review": [],
            "overall_summary": reason,
        }
    )


def standard_audit_node(
    state: StandardAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StandardAuditOutput:
    """
    title: 报告标准数据组装
    desc: 节点标题由「标准有效性审核」更名为「报告标准数据组装」，节点 id/文件名/配置/入参出参与业务逻辑均不变；调用大模型审核原始记录中的检测依据标准，判断标准是否废止/即将废止、是否适配样品类型，输出 rptStdAudit JSON（固定带 label=标准有效性审核）；LIMS 标准台账取不到、原始记录缺失或原始记录文件无效时不进行审核，结论输出待确认并说明原因（reason），不判不合规
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 没有原始记录 / 原始记录全部无效：原始记录侧标准审核不执行、不输出结果
    if not origin_text_available(state.originTexts):
        logger.info("未提供有效原始记录，跳过原始记录标准审核且不输出结果")
        return StandardAuditOutput(rptStdAudit="")

    lims_data: Dict[str, Any] = state.limsStandardData if isinstance(state.limsStandardData, dict) else {}
    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    standards = lims_data.get("standards", [])
    standards_lines: List[str] = _lims_standard_lines(standards)

    file_urls: List[str] = [f.url for f in state.orginfiles if isinstance(f.url, str) and f.url.strip()]
    file_names: str = _origin_file_names(file_urls)
    file_text: str = _join_texts(state.originTexts)

    ly_name = str(state.lyName or "").strip()
    test_name = str(state.testName or "").strip()
    sample_no = str(report_data.get("sampleNo", "") or "").strip()

    if not standards_lines and not file_text.strip():
        logger.info("原始记录标准审核：LIMS 未返回标准数据且无原始记录正文，结论待确认（不进行审核）")
        return StandardAuditOutput(
            rptStdAudit=_skip_payload(file_names, "未获取到原始记录标准台账（接口失败或台账未维护）且无原始记录正文，无法审核检测标准，需人工确认")
        )

    lims_state: str = ""
    lims_message: str = ""
    if isinstance(state.limsStandardStatus, dict):
        lims_state = str(state.limsStandardStatus.get("status", "") or "").strip()
        lims_message = str(state.limsStandardStatus.get("message", "") or "").strip()
    if not standards_lines or lims_state == "error":
        logger.info("原始记录标准审核：LIMS 标准台账未取到数据，结论待确认（不判现行/废止）")
        return StandardAuditOutput(
            rptStdAudit=_skip_payload(
                file_names,
                f"{lims_message or 'LIMS 标准台账未返回数据（接口失败或台账未维护）'}，无法判断标准现行/废止状态，本次不进行标准审核，需人工确认",
            )
        )

    output_text = _build_output(standards_lines, file_names, file_text, ly_name, test_name, sample_no)
    try:
        result = call_review_llm(ctx, config, {"output": output_text})
    except Exception as exc:
        logger.exception("原始记录标准审核调用大模型失败")
        return StandardAuditOutput(
            rptStdAudit=_dump(
                {
                    "file_name": file_names,
                    "status": _STATUS_PENDING,
                    "reason": f"标准审核调用大模型失败：{exc}，需人工复核",
                    "standard_review": [],
                    "overall_summary": f"标准审核调用大模型失败：{exc}",
                }
            )
        )

    raw_status = str(result.get("status", "") or "").strip()
    review = _normalize_review(result.get("standard_review"))
    status = _normalize_status(raw_status)
    overall = str(result.get("overall_summary", "") or "").strip()
    model_file_name = str(result.get("file_name", "") or "").strip()
    if "无效原始记录" in raw_status or "无效原始记录" in overall:
        status = _STATUS_PENDING
        overall = overall or "无效原始记录文件：文件内容不含可审核的检测标准信息，本次不进行标准审核"
    if not review and status == _STATUS_PASS:
        overall = overall or "未识别到需核查的原始记录检测标准"
    if not overall:
        overall = "标准审核完成"

    payload: Dict[str, Any] = {
        "file_name": model_file_name or file_names,
        "status": status,
        "reason": overall if status == _STATUS_PENDING else "",
        "standard_review": review,
        "overall_summary": overall,
    }
    logger.info(f"原始记录标准审核完成: status={status}, 标准数={len(review)}")
    return StandardAuditOutput(rptStdAudit=_dump(payload))

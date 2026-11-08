"""审核节点：仪器有效性审核（原始记录侧，大模型实现）"""
import json
import logging
import os
from typing import Any, Dict, List
from urllib.parse import unquote, urlparse

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import InstrumentAuditInput, InstrumentAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._doc_text_cache import read_doc_texts
from graphs.nodes._audit_utils import origin_text_available

logger = logging.getLogger(__name__)

# LIMS 仪器记录中可能出现的字段名
_ID_KEYS: List[str] = ["equipmentCode", "编号", "仪器编号", "equipmentNo", "code"]
_NAME_KEYS: List[str] = ["equipmentName", "名称", "仪器名称", "name"]
_EXPIRY_KEYS: List[str] = ["measureValidityDate", "检定有效期至", "有效期至", "校准有效期", "validityDate"]
_STATUS_KEYS: List[str] = ["measureStatus", "状态", "检定状态", "校准状态"]
_SCOPE_KEYS: List[str] = ["适用范围", "适用项目", "适用标准", "scope"]

# 送入模型的文件正文上限（字符）
_MAX_FILE_CHARS: int = 5000

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_STATUS_PENDING: str = "待确认"
_STATUS_INVALID: str = "不合规"

_LABEL: str = "仪器有效性审核"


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


def _join_texts(texts: Any) -> str:
    """拼接原始记录全文"""
    if not isinstance(texts, list):
        return ""
    parts: List[str] = [t for t in read_doc_texts(texts) if t.strip()]
    return "\n".join(parts)


def _device_lines(items: Any) -> List[str]:
    """把仪器清单整理为可读文本行（兼容 equipmentName/equipmentNo 与 name/no）"""
    lines: List[str] = []
    if not isinstance(items, list):
        return lines
    seen: set = set()
    for idx, raw in enumerate(items, start=1):
        if not isinstance(raw, dict):
            continue
        code = _first_value(raw, ["equipmentNo", "no", "instrument_id", "编号"])
        name = _first_value(raw, ["equipmentName", "name", "instrument_name", "名称"])
        if not code and not name:
            continue
        key = (code or name).strip().upper()
        if key in seen:
            continue
        seen.add(key)
        parts: List[str] = [f"{idx}. 仪器编号：{code or '未提供'}"]
        parts.append(f"名称：{name or '未提供'}")
        expiry = _first_value(raw, _EXPIRY_KEYS)
        if expiry:
            parts.append(f"校准有效期至：{expiry}")
        status = _first_value(raw, _STATUS_KEYS)
        if status:
            parts.append(f"状态：{status}")
        scope = _first_value(raw, _SCOPE_KEYS)
        if scope:
            parts.append(f"适用范围：{scope}")
        lines.append("；".join(parts))
    return lines


def _lims_lines(records: Any) -> List[str]:
    """把 LIMS 仪器台账整理为可读文本行"""
    return _device_lines(records)


def _build_output(
    org_lines: List[str],
    lims_lines: List[str],
    file_names: str,
    file_text: str,
    test_date: str,
    ly_name: str,
    test_name: str,
) -> str:
    """组装用户提示词 {{output}} 的内容"""
    org_block = "\n".join(org_lines) if org_lines else "无"
    lims_block = "\n".join(lims_lines) if lims_lines else "无"
    info_block = (
        f"文件：{file_names or '未提供'}；检测日期：{test_date or '未提供'}；"
        f"领域：{ly_name or '未提供'}；检测项目：{test_name or '未提供'}"
    )
    text_block = file_text[:_MAX_FILE_CHARS] if file_text else "未提供"
    return (
        f"【原始记录仪器设备数据】\n{org_block}\n\n"
        f"【LIMS 仪器台账】\n{lims_block}\n\n"
        f"【原始记录文件信息】\n{info_block}\n\n"
        f"【原始记录文件内容】\n{text_block}"
    )


def _normalize_status(value: Any) -> str:
    """归一化整体结论：通过/不通过/待确认（数据不足、无效原始记录一律归入待确认，不判不合规）"""
    text = str(value or "").strip()
    if text in ("通过", "符合", "合格", "有效"):
        return _STATUS_PASS
    if text in ("不通过", "未通过", "不符合", "不合格"):
        return _STATUS_FAIL
    return _STATUS_PENDING


def _normalize_adapt(value: Any) -> str:
    """归一化适配性：适配/不适配"""
    text = str(value or "").strip()
    if text in ("适配", "是", "符合", "true", "True"):
        return "适配"
    return "不适配"


def _normalize_calibration(value: Any) -> str:
    """归一化校准状态：有效期内/超期/无校准信息"""
    text = str(value or "").strip()
    if text in ("有效期内", "在有效期", "有效", "正常"):
        return "有效期内"
    if text in ("超期", "过期", "失效", "已过期"):
        return "超期"
    return "无校准信息"


def _normalize_review(items: Any) -> List[Dict[str, Any]]:
    """归一化 instrument_review 列表"""
    review: List[Dict[str, Any]] = []
    if not isinstance(items, list):
        return review
    for raw in items:
        if not isinstance(raw, dict):
            continue
        code = str(raw.get("instrument_id", "") or "").strip()
        name = str(raw.get("instrument_name", "") or "").strip()
        if not code and not name:
            continue
        expiry_raw = raw.get("calibration_expiry")
        expiry = str(expiry_raw).strip() if isinstance(expiry_raw, str) else ""
        summary_raw = raw.get("summary")
        summary = str(summary_raw).strip() if isinstance(summary_raw, str) else ""
        review.append(
            {
                "instrument_id": code or "未提供",
                "instrument_name": name or "未提供",
                "adapt": _normalize_adapt(raw.get("adapt")),
                "calibration_status": _normalize_calibration(raw.get("calibration_status")),
                "calibration_expiry": expiry if expiry and expiry.lower() != "null" else None,
                "summary": summary if summary and summary.lower() != "null" else None,
            }
        )
    return review


def _dump(payload: Dict[str, Any]) -> str:
    """序列化为 JSON 字符串（统一补充 label 标识）"""
    payload.setdefault("label", _LABEL)
    return json.dumps(payload, ensure_ascii=False)


def _skip_payload(file_names: str, test_date: str, reason: str) -> str:
    """数据取不到、不进行审核时的输出：结论为待确认并说明原因（不判不合规）"""
    return _dump(
        {
            "file_name": file_names,
            "status": _STATUS_PENDING,
            "reason": reason,
            "test_date": test_date or None,
            "instrument_review": [],
            "overall_summary": reason,
        }
    )


def instrument_audit_node(
    state: InstrumentAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> InstrumentAuditOutput:
    """
    title: 仪器有效性审核
    desc: 调用大模型审核原始记录中使用的仪器设备，依据 LIMS 检定有效期判断是否超期、依据仪器适用范围判断是否适配检测项目，输出 rptDevAudit JSON；没有原始记录、原始记录全部无效、原始记录未解析出仪器数据或 LIMS 仪器台账取不到时均不进行审核，结论输出待确认并说明原因（reason），不判不合规
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 没有原始记录 / 原始记录全部无效：原始记录侧仪器审核不执行、不输出结果
    if not origin_text_available(state.originTexts):
        logger.info("未提供有效原始记录，跳过原始记录仪器审核且不输出结果")
        return InstrumentAuditOutput(rptDevAudit="")

    origin_data: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}
    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    lims_data: Dict[str, Any] = state.limsEquipmentData if isinstance(state.limsEquipmentData, dict) else {}

    org_equipment: List[Any] = []
    origin_equipment: Any = origin_data.get("equipment")
    if isinstance(origin_equipment, list):
        org_equipment.extend(origin_equipment)
    if isinstance(state.equipmentList, list):
        org_equipment.extend(state.equipmentList)
    org_lines: List[str] = _device_lines(org_equipment)

    lims_records = lims_data.get("equipment")
    lims_lines: List[str] = _lims_lines(lims_records)

    file_urls: List[str] = [f.url for f in state.orginfiles if isinstance(f.url, str) and f.url.strip()]
    file_names: str = _origin_file_names(file_urls)
    file_text: str = _join_texts(state.originTexts)

    test_date = str(origin_data.get("testDate") or report_data.get("testDate") or "").strip()
    ly_name = str(state.lyName or "").strip()
    test_name = str(state.testName or "").strip()

    if not org_lines:
        logger.info("原始记录仪器审核：原始记录未解析出仪器设备数据，结论待确认（不进行审核）")
        return InstrumentAuditOutput(
            rptDevAudit=_skip_payload(file_names, test_date, "原始记录中未解析出仪器设备数据（未提供或解析失败），无法审核仪器设备，需人工确认")
        )

    if not file_text.strip() and not lims_lines:
        logger.info("原始记录仪器审核：无原始记录正文且无 LIMS 仪器台账，结论待确认（不进行审核）")
        return InstrumentAuditOutput(
            rptDevAudit=_skip_payload(file_names, test_date, "未取到原始记录正文与 LIMS 仪器台账，无法审核仪器设备，需人工确认")
        )

    lims_status: str = ""
    lims_message: str = ""
    if isinstance(state.limsEquipmentStatus, dict):
        lims_status = str(state.limsEquipmentStatus.get("status", "") or "").strip()
        lims_message = str(state.limsEquipmentStatus.get("message", "") or "").strip()
    if not lims_lines or lims_status == "error":
        logger.info("原始记录仪器审核：LIMS 仪器台账未取到数据，结论待确认（不判超期）")
        lims_reason: str = lims_message or "LIMS 仪器台账未返回数据（接口失败或台账未维护）"
        return InstrumentAuditOutput(
            rptDevAudit=_skip_payload(
                file_names,
                test_date,
                f"{lims_reason}，无法判断仪器检定有效期与适配性，本次不进行仪器设备审核，需人工确认",
            )
        )

    output_text = _build_output(org_lines, lims_lines, file_names, file_text, test_date, ly_name, test_name)
    try:
        result = call_review_llm(ctx, config, {"output": output_text})
    except Exception as exc:
        logger.exception("原始记录仪器审核调用大模型失败")
        return InstrumentAuditOutput(
            rptDevAudit=_dump(
                {
                    "file_name": file_names,
                    "status": _STATUS_PENDING,
                    "test_date": test_date or None,
                    "instrument_review": [],
                    "overall_summary": f"仪器设备审核调用大模型失败：{exc}",
                }
            )
        )

    review = _normalize_review(result.get("instrument_review"))
    status = _normalize_status(result.get("status"))
    overall = str(result.get("overall_summary", "") or "").strip()
    model_file_name = str(result.get("file_name", "") or "").strip()
    model_test_date = result.get("test_date")
    resolved_test_date = (
        str(model_test_date).strip() if isinstance(model_test_date, str) and model_test_date.strip() else test_date
    )
    if resolved_test_date.lower() == "null":
        resolved_test_date = ""

    if review and status == _STATUS_PASS:
        has_problem = any(
            item.get("adapt") == "不适配" or item.get("calibration_status") != "有效期内" for item in review
        )
        if has_problem:
            status = _STATUS_FAIL
    if not review and status == _STATUS_PASS:
        status = _STATUS_PENDING
        overall = overall or "未识别到需核查的原始记录仪器设备"
    if not overall:
        overall = "仪器设备审核完成"

    payload: Dict[str, Any] = {
        "file_name": model_file_name or file_names,
        "status": status,
        "reason": overall if status == _STATUS_PENDING else "",
        "test_date": resolved_test_date or None,
        "instrument_review": review,
        "overall_summary": overall,
    }
    logger.info(f"原始记录仪器审核完成: status={status}, 仪器数={len(review)}")
    return InstrumentAuditOutput(rptDevAudit=_dump(payload))

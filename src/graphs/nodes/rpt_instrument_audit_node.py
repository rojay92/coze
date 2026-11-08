"""审核节点：原始记录仪器一致性审核（报告侧，大模型实现）"""
import json
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import RptInstrumentAuditInput, RptInstrumentAuditOutput
from graphs.nodes._llm_helper import call_review_llm

logger = logging.getLogger(__name__)

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_STATUS_UNKNOWN: str = "无法判定"
_STATUS_PENDING: str = "待确认"

_MATCHED_SAME: str = "一致"
_MATCHED_DIFF: str = "不一致"

_MODE_CONSISTENCY: str = "一致性"
_MODE_FULL: str = "全量"

_NO_ORIGIN_DEV: str = "无原始记录文件"


def _first_value(record: Dict[str, Any], keys: List[str]) -> str:
    """从记录中按候选键取首个非空字符串"""
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)):
            return str(value)
    return ""


def _norm(value: str) -> str:
    """归一化仪器编号/名称，便于一致性比对"""
    text = str(value or "").strip().upper()
    text = text.replace("（", "(").replace("）", ")")
    return "".join(ch for ch in text if not ch.isspace())


def _device_list(items: Any) -> List[Dict[str, str]]:
    """归一化仪器清单为 [{instrument_id, instrument_name}]"""
    result: List[Dict[str, str]] = []
    if not isinstance(items, list):
        return result
    seen: set = set()
    for raw in items:
        if not isinstance(raw, dict):
            continue
        code = _first_value(raw, ["equipmentNo", "no", "instrument_id", "编号"])
        name = _first_value(raw, ["equipmentName", "name", "instrument_name", "名称"])
        if not code and not name:
            continue
        key = f"{_norm(code)}|{_norm(name)}"
        if key in seen:
            continue
        seen.add(key)
        result.append({"instrument_id": code, "instrument_name": name})
    return result


def _device_text(devices: List[Dict[str, str]]) -> str:
    """把仪器清单整理为可读文本"""
    if not devices:
        return "无"
    lines: List[str] = []
    for idx, item in enumerate(devices, start=1):
        lines.append(
            f"{idx}. 仪器编号：{item.get('instrument_id') or '未提供'}；"
            f"名称：{item.get('instrument_name') or '未提供'}"
        )
    return "\n".join(lines)


def _org_devices(dev_audit: Dict[str, Any]) -> List[Dict[str, str]]:
    """从原始记录仪器审核结果中提取仪器清单"""
    review = dev_audit.get("instrument_review")
    if not isinstance(review, list):
        return []
    devices: List[Dict[str, str]] = []
    for raw in review:
        if not isinstance(raw, dict):
            continue
        code = str(raw.get("instrument_id", "") or "").strip()
        name = str(raw.get("instrument_name", "") or "").strip()
        if not code and not name:
            continue
        if code == "未提供" and name == "未提供":
            continue
        devices.append(
            {
                "instrument_id": "" if code == "未提供" else code,
                "instrument_name": "" if name == "未提供" else name,
            }
        )
    return devices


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


def _normalize_matched(value: Any, consistency: bool) -> str:
    """归一化一致性/适配性结论"""
    text = str(value or "").strip()
    if consistency:
        if text in ("一致", "是", "相同", "相符"):
            return _MATCHED_SAME
        if text in ("不一致", "否", "不同", "不符"):
            return _MATCHED_DIFF
        return _STATUS_UNKNOWN
    allowed = (
        "适配｜有效期内",
        "适配｜超期",
        "不适配｜超期",
        "不适配｜有效期内",
    )
    normalized = text.replace("|", "｜").replace(" ", "")
    if normalized in allowed:
        return normalized
    has_adapt = "适配" in normalized and "不适配" not in normalized
    has_expired = "超期" in normalized
    if has_adapt and not has_expired:
        return "适配｜有效期内"
    if has_adapt and has_expired:
        return "适配｜超期"
    if not has_adapt and has_expired:
        return "不适配｜超期"
    if "不适配" in normalized:
        return "不适配｜有效期内"
    return "适配｜超期"


def _dump(payload: Dict[str, Any]) -> str:
    """序列化为 JSON 字符串"""
    return json.dumps(payload, ensure_ascii=False)


def _consistency_payload(
    org_dev: List[Dict[str, str]],
    rpt_dev: List[Dict[str, str]],
    status: str,
    matched: str,
    summary: str,
    reason: str = "",
) -> Dict[str, Any]:
    """一致性模式输出"""
    return {
        "status": status,
        "reason": reason,
        "matched": matched,
        "orgDev": org_dev,
        "rptDev": rpt_dev,
        "summary": summary,
    }


def _full_fallback_payload(
    rpt_dev: List[Dict[str, str]],
    status: str,
    matched: str,
    summary: str,
    reason: str = "",
) -> Dict[str, Any]:
    """全量模式兜底输出"""
    return {
        "status": status,
        "reason": reason,
        "matched": matched,
        "orgDev": _NO_ORIGIN_DEV,
        "rptDev": rpt_dev,
        "summary": summary,
    }


def rpt_instrument_audit_node(
    state: RptInstrumentAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptInstrumentAuditOutput:
    """
    title: 原始记录仪器一致性审核
    desc: 调用大模型审核报告中的仪器设备；原始记录已有仪器数据时只判断两侧仪器是否一致，否则判断报告仪器是否超期、是否适配检测项目，输出 rptDevAudit JSON；两侧均无仪器数据、LIMS 仪器台账取不到或模型无法判定时不进行审核，结论输出待确认并说明原因（reason），不判不合规
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    origin_data: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}
    lims_data: Dict[str, Any] = state.limsEquipmentData if isinstance(state.limsEquipmentData, dict) else {}

    dev_audit: Dict[str, Any] = {}
    if isinstance(state.DevAudit, str) and state.DevAudit.strip().startswith("{"):
        try:
            parsed = json.loads(state.DevAudit)
            if isinstance(parsed, dict):
                dev_audit = parsed
        except json.JSONDecodeError:
            logger.warning("DevAudit 非合法 JSON，按无原始记录仪器数据处理")

    org_dev: List[Dict[str, str]] = _org_devices(dev_audit)
    rpt_dev: List[Dict[str, str]] = _device_list(report_data.get("equipment"))
    lims_dev: List[Dict[str, str]] = _device_list(lims_data.get("equipment"))

    consistency: bool = bool(org_dev)

    if not rpt_dev and not org_dev:
        reason_no_dev: str = "报告与原始记录均未解析出仪器设备数据，无法审核仪器设备，需人工确认"
        payload = _consistency_payload(
            org_dev,
            rpt_dev,
            _STATUS_PENDING,
            _STATUS_UNKNOWN,
            reason_no_dev,
            reason_no_dev,
        )
        logger.info("报告仪器审核：两侧均未解析到仪器设备，结论待确认（不进行审核）")
        return RptInstrumentAuditOutput(rptDevAudit=_dump(payload))

    if consistency and not rpt_dev:
        payload = _consistency_payload(
            org_dev,
            rpt_dev,
            _STATUS_FAIL,
            _MATCHED_DIFF,
            "报告未列出仪器设备，与原始记录中的仪器不一致",
        )
        logger.info("报告仪器审核：报告无仪器设备，判定不一致")
        return RptInstrumentAuditOutput(rptDevAudit=_dump(payload))

    test_date = str(origin_data.get("testDate") or report_data.get("testDate") or "").strip()
    ly_name = str(state.lyName or "").strip()
    test_name = str(state.testName or "").strip()
    mode = _MODE_CONSISTENCY if consistency else _MODE_FULL

    # 全量模式依赖 LIMS 台账判断检定有效期与适配性：台账取不到时不审核，结论为待确认
    lims_state: str = ""
    lims_message: str = ""
    if isinstance(state.limsEquipmentStatus, dict):
        lims_state = str(state.limsEquipmentStatus.get("status", "") or "").strip()
        lims_message = str(state.limsEquipmentStatus.get("message", "") or "").strip()
    if not consistency and (not lims_dev or lims_state == "error"):
        reason_no_ledger: str = f"{lims_message or 'LIMS 仪器台账未返回数据（接口失败或台账未维护）'}，无法判断报告仪器检定有效期与适配性，本次不进行仪器设备审核，需人工确认"
        payload = _full_fallback_payload(rpt_dev, _STATUS_PENDING, _STATUS_UNKNOWN, reason_no_ledger, reason_no_ledger)
        logger.info("报告仪器审核：LIMS 仪器台账未取到数据，结论待确认（不进行审核）")
        return RptInstrumentAuditOutput(rptDevAudit=_dump(payload))

    info_block = (
        f"审核模式：{mode}；检测日期：{test_date or '未提供'}；"
        f"领域：{ly_name or '未提供'}；检测项目：{test_name or '未提供'}"
    )
    output_text = (
        f"【原始记录仪器设备数据】\n{_device_text(org_dev) if org_dev else _NO_ORIGIN_DEV}\n\n"
        f"【报告仪器设备数据】\n{_device_text(rpt_dev)}\n\n"
        f"【LIMS 仪器台账】\n{_device_text(lims_dev)}\n\n"
        f"【审核信息】\n{info_block}"
    )

    try:
        result = call_review_llm(ctx, config, {"output": output_text})
    except Exception as exc:
        logger.exception("报告仪器审核调用大模型失败")
        fail_reason: str = f"报告仪器审核调用大模型失败：{exc}，需人工复核"
        if consistency:
            payload = _consistency_payload(
                org_dev, rpt_dev, _STATUS_PENDING, _STATUS_UNKNOWN, fail_reason, fail_reason
            )
        else:
            payload = _full_fallback_payload(
                rpt_dev, _STATUS_PENDING, _STATUS_UNKNOWN, fail_reason, fail_reason
            )
        return RptInstrumentAuditOutput(rptDevAudit=_dump(payload))

    model_org = _device_list(result.get("orgDev"))
    model_rpt = _device_list(result.get("rptDev"))
    summary = str(result.get("summary", "") or "").strip()

    if consistency:
        org_final = model_org or org_dev
        rpt_final = model_rpt or rpt_dev
        matched = _normalize_matched(result.get("matched"), consistency=True)
        if matched == _STATUS_UNKNOWN:
            org_keys = {_norm(f"{d.get('instrument_id')}|{d.get('instrument_name')}") for d in org_final}
            rpt_keys = {_norm(f"{d.get('instrument_id')}|{d.get('instrument_name')}") for d in rpt_final}
            matched = _MATCHED_SAME if org_keys == rpt_keys else _MATCHED_DIFF
        status = _STATUS_PASS if matched == _MATCHED_SAME else _STATUS_FAIL
        if not summary:
            summary = "报告与原始记录仪器设备一致" if matched == _MATCHED_SAME else "报告与原始记录仪器设备不一致"
        payload = _consistency_payload(org_final, rpt_final, status, matched, summary)
        logger.info(f"报告仪器审核（一致性模式）完成: status={status}, matched={matched}")
        return RptInstrumentAuditOutput(rptDevAudit=_dump(payload))

    rpt_final = model_rpt or rpt_dev
    matched_full = _normalize_matched(result.get("matched"), consistency=False)
    status = _STATUS_PASS if matched_full == "适配｜有效期内" else _STATUS_FAIL
    status = _normalize_status(result.get("status"), allow_unknown=True) if status == _STATUS_PASS else status
    if status == _STATUS_UNKNOWN:
        # 模型无法判定（数据不足）不属于不合规，统一为待确认
        status = _STATUS_PENDING
    if not summary:
        summary = (
            "报告仪器均在检定有效期内且适配检测项目"
            if status == _STATUS_PASS
            else "报告存在超期或不适配的仪器设备"
        )
    payload = _full_fallback_payload(
        rpt_final,
        status,
        matched_full,
        summary,
        summary if status == _STATUS_PENDING else "",
    )
    logger.info(f"报告仪器审核（全量模式）完成: status={status}, matched={matched_full}")
    return RptInstrumentAuditOutput(rptDevAudit=_dump(payload))

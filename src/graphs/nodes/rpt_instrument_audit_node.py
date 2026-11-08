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
_STATUS_PENDING: str = "待确认"
_STATUS_UNKNOWN: str = "无法判定"

_LABEL: str = "原始记录仪器一致性审核"

_MATCHED_SAME: str = "一致"
_MATCHED_DIFF: str = "不一致"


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


def _dump(payload: Dict[str, Any]) -> str:
    """序列化为 JSON 字符串"""
    return json.dumps(payload, ensure_ascii=False)


def _payload(
    org_dev: List[Dict[str, str]],
    rpt_dev: List[Dict[str, str]],
    status: str,
    matched: str,
    summary: str,
    reason: str = "",
) -> Dict[str, Any]:
    """组装一致性审核输出"""
    return {
        "label": _LABEL,
        "status": status,
        "reason": reason,
        "matched": matched,
        "orgDev": org_dev,
        "rptDev": rpt_dev,
        "summary": summary,
    }


def _pending(
    org_dev: List[Dict[str, str]],
    rpt_dev: List[Dict[str, str]],
    reason: str,
) -> RptInstrumentAuditOutput:
    """输出待确认结论（不判不合规）"""
    payload = _payload(org_dev, rpt_dev, _STATUS_PENDING, _STATUS_UNKNOWN, reason, reason)
    return RptInstrumentAuditOutput(originDevAudit=_dump(payload))


def rpt_instrument_audit_node(
    state: RptInstrumentAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptInstrumentAuditOutput:
    """
    title: 原始记录仪器一致性审核
    desc: 仅依据报告结构化数据与原始记录结构化数据，比对两侧仪器设备的编号与名称是否一致；报告与原始记录均无仪器数据、原始记录结构化数据缺失或模型无法判定时输出待确认并说明原因，不判不合规
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    origin_data: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}

    rpt_dev: List[Dict[str, str]] = _device_list(report_data.get("equipment"))
    org_dev: List[Dict[str, str]] = _device_list(origin_data.get("equipment"))

    if not rpt_dev and not org_dev:
        logger.info("仪器一致性审核：两侧均未解析到仪器设备，结论待确认（不进行审核）")
        return _pending(
            org_dev,
            rpt_dev,
            "报告与原始记录均未解析出仪器设备数据，无法进行仪器设备一致性审核，需人工确认",
        )

    if rpt_dev and not org_dev and not origin_data:
        logger.info("仪器一致性审核：未提供原始记录结构化数据，结论待确认（不进行审核）")
        return _pending(
            org_dev,
            rpt_dev,
            "未提供原始记录结构化数据（未上传原始记录或解析失败），无法比对报告仪器设备，需人工确认",
        )

    if rpt_dev and not org_dev:
        summary_missing: str = (
            f"原始记录未记录仪器设备，报告列出的 {len(rpt_dev)} 台仪器在原始记录中无对应记录"
        )
        logger.info("仪器一致性审核：原始记录无仪器设备，判定不一致")
        return RptInstrumentAuditOutput(
            originDevAudit=_dump(
                _payload(org_dev, rpt_dev, _STATUS_FAIL, _MATCHED_DIFF, summary_missing)
            )
        )

    if org_dev and not rpt_dev:
        summary_absent: str = "报告未列出仪器设备，与原始记录中的仪器不一致"
        logger.info("仪器一致性审核：报告无仪器设备，判定不一致")
        return RptInstrumentAuditOutput(
            originDevAudit=_dump(
                _payload(org_dev, rpt_dev, _STATUS_FAIL, _MATCHED_DIFF, summary_absent)
            )
        )

    output_text = (
        f"【原始记录仪器设备数据】\n{_device_text(org_dev)}\n\n"
        f"【报告仪器设备数据】\n{_device_text(rpt_dev)}"
    )

    try:
        result: Dict[str, Any] = call_review_llm(ctx, config, {"output": output_text})
    except Exception as exc:
        logger.exception("仪器一致性审核调用大模型失败")
        return _pending(
            org_dev,
            rpt_dev,
            f"仪器一致性审核调用大模型失败：{exc}，需人工复核",
        )

    model_org: List[Dict[str, str]] = _device_list(result.get("orgDev"))
    model_rpt: List[Dict[str, str]] = _device_list(result.get("rptDev"))
    summary: str = str(result.get("summary", "") or "").strip()

    org_final: List[Dict[str, str]] = model_org or org_dev
    rpt_final: List[Dict[str, str]] = model_rpt or rpt_dev

    matched_text: str = str(result.get("matched", "") or "").strip()
    if matched_text in ("一致", "是", "相同", "相符"):
        matched: str = _MATCHED_SAME
    elif matched_text in ("不一致", "否", "不同", "不符"):
        matched = _MATCHED_DIFF
    else:
        matched = ""

    if not matched:
        org_keys: set = {_norm(f"{d.get('instrument_id')}|{d.get('instrument_name')}") for d in org_final}
        rpt_keys: set = {_norm(f"{d.get('instrument_id')}|{d.get('instrument_name')}") for d in rpt_final}
        matched = _MATCHED_SAME if org_keys == rpt_keys else _MATCHED_DIFF
        logger.info(f"仪器一致性审核：模型未给出明确结论，按清单集合比对得 matched={matched}")

    status: str = _STATUS_PASS if matched == _MATCHED_SAME else _STATUS_FAIL
    if not summary:
        summary = "报告与原始记录仪器设备一致" if matched == _MATCHED_SAME else "报告与原始记录仪器设备不一致"

    logger.info(f"仪器一致性审核完成: status={status}, matched={matched}")
    return RptInstrumentAuditOutput(
        originDevAudit=_dump(_payload(org_final, rpt_final, status, matched, summary))
    )

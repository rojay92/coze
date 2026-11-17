"""审核节点：原始记录仪器一致性审核（报告侧，按文件逐份审核）"""
import json
import logging
import re
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import OriginBaseDataItem, RptInstrumentAuditInput, RptInstrumentAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._equipment_extract_helper import strip_dangling_brackets
from graphs.nodes._file_item import build_grouped_result

logger = logging.getLogger(__name__)

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"

# 子项结论只有两个取值（原 matched 的「一致/不一致」，无法判定归为一致）
_SUB_SAME: str = "一致"
_SUB_DIFF: str = "不一致"

_LABEL: str = "原始记录仪器一致性审核"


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
    """归一化仪器编号/名称，便于一致性比对（先裁掉首尾孤立括号并折叠重复括号，避免误报）"""
    text = strip_dangling_brackets(str(value or "")).strip().upper()
    text = re.sub(r"[（(]{2,}", "（", text)
    text = re.sub(r"[）)]{2,}", "）", text)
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
        code = _first_value(
            raw, ["equipmentNo", "no", "code", "equipmentCode", "instrumentNo", "instrument_id", "编号"]
        )
        name = _first_value(
            raw, ["equipmentName", "name", "instrumentName", "instrument_name", "名称"]
        )
        # 名称首尾孤立括号在此统一裁掉（历史抽取数据可能残留「（」），展示与比对都用清洗后的值
        name = strip_dangling_brackets(name)
        if not code and not name:
            continue
        key = f"{_norm(code)}|{_norm(name)}"
        if key in seen:
            continue
        seen.add(key)
        result.append({"instrument_id": code, "instrument_name": name})
    return result


def _device_text(devices: List[Dict[str, str]]) -> str:
    """把仪器清单整理为可读文本（供大模型输入使用）"""
    if not devices:
        return "无"
    lines: List[str] = []
    for idx, item in enumerate(devices, start=1):
        lines.append(
            f"{idx}. 仪器编号：{item.get('instrument_id') or '未提供'}；"
            f"名称：{item.get('instrument_name') or '未提供'}"
        )
    return "\n".join(lines)


def _device_label(device: Dict[str, str]) -> str:
    """把单台仪器拼为「名称（编号）」，缺失一侧时只保留另一侧"""
    code: str = str(device.get("instrument_id", "") or "").strip()
    name: str = strip_dangling_brackets(str(device.get("instrument_name", "") or "").strip())
    if name and code:
        return f"{name}（{code}）"
    return name or code


def _device_labels(devices: List[Dict[str, str]]) -> str:
    """把仪器清单拼为「名称（编号）、名称（编号）」文本"""
    labels: List[str] = [label for label in (_device_label(d) for d in devices) if label]
    return "、".join(labels)


def _device_key(device: Dict[str, str]) -> str:
    """比对用的仪器键：优先编号，编号缺失时退回名称"""
    code: str = _norm(str(device.get("instrument_id", "") or ""))
    name: str = _norm(str(device.get("instrument_name", "") or ""))
    return code or name


def _with_index(rows: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """给明细补 1-based index（字段顺序：index / rptReviewValue / originReviewValue / subStatus / summary）"""
    details: List[Dict[str, Any]] = []
    for offset, row in enumerate(rows, start=1):
        details.append(
            {
                "index": offset,
                "rptReviewValue": str(row.get("rptReviewValue", "") or "").strip(),
                "originReviewValue": str(row.get("originReviewValue", "") or "").strip(),
                "subStatus": str(row.get("subStatus", "") or "").strip() or _SUB_SAME,
                "summary": str(row.get("summary", "") or "").strip(),
            }
        )
    return details


def _exec_details(summary: str) -> List[Dict[str, Any]]:
    """无法比对场景的单一明细行（结论按一致处理，原因写入 summary）"""
    return _with_index(
        [
            {
                "rptReviewValue": "",
                "originReviewValue": "",
                "subStatus": _SUB_SAME,
                "summary": summary,
            }
        ]
    )


def _diff_rows(
    org_dev: List[Dict[str, str]], rpt_dev: List[Dict[str, str]]
) -> List[Dict[str, str]]:
    """逐台比对两侧仪器，返回差异明细行（无差异时返回空列表）"""
    org_map: Dict[str, Dict[str, str]] = {}
    for device in org_dev:
        org_map[_device_key(device)] = device
    rpt_map: Dict[str, Dict[str, str]] = {}
    for device in rpt_dev:
        rpt_map[_device_key(device)] = device

    rows: List[Dict[str, str]] = []
    keys: List[str] = list(rpt_map.keys()) + [key for key in org_map if key not in rpt_map]
    for key in keys:
        rpt_device: Dict[str, str] = rpt_map.get(key, {})
        org_device: Dict[str, str] = org_map.get(key, {})
        rpt_text: str = _device_label(rpt_device) if rpt_device else ""
        org_text: str = _device_label(org_device) if org_device else ""
        if not rpt_device:
            rows.append(
                {
                    "rptReviewValue": "",
                    "originReviewValue": org_text,
                    "subStatus": _SUB_DIFF,
                    "summary": f"该份原始记录登记了仪器「{org_text}」，报告中未登记该仪器",
                }
            )
            continue
        if not org_device:
            rows.append(
                {
                    "rptReviewValue": rpt_text,
                    "originReviewValue": "",
                    "subStatus": _SUB_DIFF,
                    "summary": f"报告登记了仪器「{rpt_text}」，该份原始记录中未登记该仪器",
                }
            )
            continue
        if _norm(rpt_text) != _norm(org_text):
            rows.append(
                {
                    "rptReviewValue": rpt_text,
                    "originReviewValue": org_text,
                    "subStatus": _SUB_DIFF,
                    "summary": f"同一编号仪器的名称不一致：报告为「{rpt_text}」，原始记录为「{org_text}」",
                }
            )
    return rows


def _compare_details(
    org_dev: List[Dict[str, str]],
    rpt_dev: List[Dict[str, str]],
    model_summary: str = "",
) -> List[Dict[str, Any]]:
    """生成单份原始记录的仪器一致性明细（不一致逐台列出，一致时汇总一条）"""
    rows: List[Dict[str, str]] = _diff_rows(org_dev, rpt_dev)
    if rows:
        tail_note: str = str(model_summary or "").strip()
        if tail_note:
            if len(tail_note) > 120:
                tail_note = f"{tail_note[:120]}…"
            tail: str = str(rows[-1].get("summary", "") or "")
            rows[-1]["summary"] = f"{tail}；补充说明：{tail_note}"
        return _with_index(rows)

    rpt_text: str = _device_labels(rpt_dev)
    org_text: str = _device_labels(org_dev)
    summary: str = model_summary or (
        f"报告与原始记录登记的仪器设备完全一致（共 {len(rpt_dev)} 台）：{rpt_text}"
    )
    return _with_index(
        [
            {
                "rptReviewValue": rpt_text,
                "originReviewValue": org_text,
                "subStatus": _SUB_SAME,
                "summary": summary,
            }
        ]
    )


def _one_side_details(
    devices: List[Dict[str, str]], report_side: bool
) -> List[Dict[str, Any]]:
    """单侧有仪器时的明细：逐台标记不一致并说明缺失方"""
    rows: List[Dict[str, str]] = []
    for device in devices:
        label: str = _device_label(device)
        if report_side:
            rows.append(
                {
                    "rptReviewValue": label,
                    "originReviewValue": "",
                    "subStatus": _SUB_DIFF,
                    "summary": f"报告登记了仪器「{label}」，该份原始记录未记录任何仪器设备",
                }
            )
        else:
            rows.append(
                {
                    "rptReviewValue": "",
                    "originReviewValue": label,
                    "subStatus": _SUB_DIFF,
                    "summary": f"该份原始记录登记了仪器「{label}」，报告未列出任何仪器设备",
                }
            )
    return _with_index(rows)


def _item_status(details: List[Dict[str, Any]]) -> str:
    """文件项结论：存在不一致明细即不通过，其余一律通过"""
    for row in details:
        if str(row.get("subStatus", "") or "") == _SUB_DIFF:
            return _STATUS_FAIL
    return _STATUS_PASS


def _file_item(details: List[Dict[str, Any]]) -> Dict[str, Any]:
    """组装单个原始记录文件的结论（itemStatus + details）"""
    return {"itemStatus": _item_status(details), "details": details}


def _ask_model(
    ctx: Context,
    config: RunnableConfig,
    org_dev: List[Dict[str, str]],
    rpt_dev: List[Dict[str, str]],
) -> str:
    """请大模型给出自然语言说明（仅用于 summary，失败不影响确定性比对结论）"""
    output_text: str = (
        f"【原始记录仪器设备数据】\n{_device_text(org_dev)}\n\n"
        f"【报告仪器设备数据】\n{_device_text(rpt_dev)}"
    )
    try:
        result: Dict[str, Any] = call_review_llm(ctx, config, {"output": output_text})
    except Exception as exc:  # noqa: BLE001 - 单份失败只影响说明文字
        logger.exception("仪器一致性审核调用大模型失败，改用确定性比对说明")
        return ""
    data: Any = result if isinstance(result, dict) else {}
    if not isinstance(data, dict):
        return ""
    return str(data.get("summary", "") or "").strip()


def _audit_single(
    ctx: Context,
    config: RunnableConfig,
    rpt_dev: List[Dict[str, str]],
    file_data: Dict[str, Any],
) -> Dict[str, Any]:
    """对单份原始记录做仪器一致性审核，返回该份结论字典"""
    org_dev: List[Dict[str, str]] = _device_list(file_data.get("equipment"))

    if not rpt_dev and not org_dev:
        return _file_item(
            _exec_details("报告与该份原始记录均未解析出仪器设备数据，未完成比对，按一致处理")
        )
    if not org_dev:
        return _file_item(_one_side_details(rpt_dev, report_side=True))
    if not rpt_dev:
        return _file_item(_one_side_details(org_dev, report_side=False))

    model_summary: str = _ask_model(ctx, config, org_dev, rpt_dev)
    return _file_item(_compare_details(org_dev, rpt_dev, model_summary))


def rpt_instrument_audit_node(
    state: RptInstrumentAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptInstrumentAuditOutput:
    """
    title: 原始记录仪器一致性审核
    desc: 对 originBaseData 中的每一份原始记录文件分别与报告仪器设备逐台比对（仪器名称+编号是否一致），结果不跨文件合并，按文件分组输出 originDevAudit（JSON 字符串：label + status + fileItem[{fileIndex,fileName,itemStatus,details[{index,rptReviewValue,originReviewValue,subStatus,summary}]}]）；rptReviewValue 存报告侧「名称（编号）」（替代原 rptDev），originReviewValue 存原始记录侧「名称（编号）」（替代原 orgDev），subStatus 只有一致/不一致（原 matched 的「无法判定」归为一致），status/itemStatus 只有通过/不通过（原「待确认」归为通过）；未提供任何原始记录时输出通过且 fileItem 为空
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    rpt_dev: List[Dict[str, str]] = _device_list(report_data.get("equipment"))

    items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not items:
        logger.info("仪器一致性审核：未提供原始记录结构化数据，结论按通过处理（不进行审核）")
        payload_absent: Dict[str, Any] = {
            "label": _LABEL,
            "status": _STATUS_PASS,
            "fileItem": [],
        }
        return RptInstrumentAuditOutput(originDevAudit=json.dumps(payload_absent, ensure_ascii=False))

    file_items: List[Dict[str, Any]] = []
    for item in items:
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        conclusion: Dict[str, Any] = _audit_single(ctx, config, rpt_dev, file_data)
        conclusion["fileIndex"] = item.fileIndex
        conclusion["fileName"] = item.fileName
        file_items.append(conclusion)

    payload: str = build_grouped_result(_LABEL, file_items)
    logger.info(
        "仪器一致性审核完成：共 %d 份，各份结论 %s",
        len(file_items),
        [row.get("itemStatus") for row in file_items],
    )
    return RptInstrumentAuditOutput(originDevAudit=payload)

"""审核节点：原始记录仪器一致性审核（以原始记录文件为主侧，逐份审核）"""
import json
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import OriginBaseDataItem, RptInstrumentAuditInput, RptInstrumentAuditOutput
from graphs.nodes._equipment_extract_helper import strip_dangling_brackets
from graphs.nodes._file_item import build_grouped_result

logger = logging.getLogger(__name__)

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_STATUS_PENDING: str = "待确认"

# 子项结论三态：一致 / 不一致 / 待确认
_SUB_SAME: str = "一致"
_SUB_DIFF: str = "不一致"
_SUB_PENDING: str = "待确认"

_LABEL: str = "原始记录仪器一致性审核"

# 记录侧没有仪器时的说明
# 「无栏位」「两侧均无数据」属于不参与比对，不产出明细；「有栏位未抽取到」属于数据缺失，判待确认
_EMPTY_NOT_EXTRACTED: str = (
    "该份原始记录原文含仪器栏位但未抽取到仪器数据，无法比对，请人工确认仪器一致性"
)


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
    """归一化仪器编号/名称（仅做格式处理：裁孤立括号、折叠重复括号、统一全半角括号、去空白、大写）"""
    text = strip_dangling_brackets(str(value or "")).strip().upper()
    text = re.sub(r"[（(]{2,}", "（", text)
    text = re.sub(r"[）)]{2,}", "）", text)
    text = text.replace("（", "(").replace("）", ")")
    return "".join(ch for ch in text if not ch.isspace())


def _device_list(items: Any) -> List[Dict[str, str]]:
    """归一化仪器清单为 [{instrument_id, instrument_name}]（此处不合并同编号不同名称，交由 _dedupe_in_file 处理）"""
    result: List[Dict[str, str]] = []
    if not isinstance(items, list):
        return result
    seen: Set[str] = set()
    for raw in items:
        if not isinstance(raw, dict):
            continue
        code = _first_value(
            raw, ["equipmentNo", "no", "code", "equipmentCode", "instrumentNo", "instrument_id", "编号"]
        )
        name = _first_value(
            raw, ["equipmentName", "name", "instrumentName", "instrument_name", "名称"]
        )
        name = strip_dangling_brackets(name)
        if not code and not name:
            continue
        key = f"{_norm(code)}|{_norm(name)}"
        if key in seen:
            continue
        seen.add(key)
        result.append({"instrument_id": code, "instrument_name": name})
    return result


def _device_label(device: Dict[str, Any]) -> str:
    """把单台仪器拼为「名称（编号）」，缺失一侧时只保留另一侧

    同编号合并多台时，名称位展示原文登记的全部名称（名称A/名称B），
    保证「原始记录侧登记的仪器都列出来」，不因去重丢失原文名称。
    """
    code: str = str(device.get("instrument_id", "") or "").strip()
    raw_names: Any = device.get("alias_names")
    name: str = strip_dangling_brackets(str(device.get("instrument_name", "") or "").strip())
    if isinstance(raw_names, list):
        display_names: List[str] = []
        for raw in raw_names:
            text: str = strip_dangling_brackets(str(raw or "").strip())
            if text and text not in display_names:
                display_names.append(text)
        if len(display_names) > 1:
            name = "/".join(display_names)
    if name and code:
        return f"{name}（{code}）"
    return name or code


def _device_labels(devices: List[Dict[str, str]]) -> str:
    """把仪器清单拼为「名称（编号）、名称（编号）」文本"""
    labels: List[str] = [label for label in (_device_label(d) for d in devices) if label]
    return "、".join(labels)


def _device_key_of(device: Dict[str, Any]) -> str:
    """文件内去重键：优先编号，编号缺失时退回名称"""
    code: str = _norm(str(device.get("instrument_id", "") or ""))
    if code:
        return f"no:{code}"
    name: str = _norm(str(device.get("instrument_name", "") or ""))
    return f"name:{name}" if name else ""


def _dedupe_in_file(
    devices: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]]]:
    """单份文件内去重（不跨文件）：同编号（无编号按名称）只保留一台

    返回 (去重后的仪器清单, 同编号下的全部归一化名称)：
    同一编号出现多个不同名称时合并为一台，名称取首个非空，其余名称进入别名表，
    比对时任一名称与报告侧相等即视为名称一致，避免脏数据被放大成多条差异；
    原文登记的全部名称同时写入 alias_names，供明细行展示（不丢原文名称）。
    """
    merged: Dict[str, Dict[str, Any]] = {}
    aliases: Dict[str, List[str]] = {}
    order: List[str] = []
    for device in devices:
        key: str = _device_key_of(device)
        if not key:
            continue
        code: str = str(device.get("instrument_id", "") or "").strip()
        name: str = str(device.get("instrument_name", "") or "").strip()
        if key not in merged:
            merged[key] = {"instrument_id": code, "instrument_name": name, "alias_names": [name] if name else []}
            order.append(key)
            if name:
                aliases[key] = [_norm(name)]
            continue
        current: Dict[str, Any] = merged[key]
        if not current.get("instrument_name") and name:
            current["instrument_name"] = name
        existed_names: List[str] = list(current.get("alias_names") or [])
        if name and name not in existed_names:
            existed_names.append(name)
        current["alias_names"] = existed_names
        normalized: str = _norm(name)
        if normalized:
            names: List[str] = aliases.setdefault(key, [])
            if normalized not in names:
                names.append(normalized)
    return [merged[key] for key in order], aliases


def _report_index(
    devices: List[Dict[str, str]],
) -> Tuple[Dict[str, List[Dict[str, str]]], Dict[str, List[Dict[str, str]]]]:
    """报告侧只读索引：编号 → 仪器列表、名称 → 仪器列表（每份文件共用同一份索引，不得标记消耗）"""
    by_code: Dict[str, List[Dict[str, str]]] = {}
    by_name: Dict[str, List[Dict[str, str]]] = {}
    for device in devices:
        code: str = _norm(str(device.get("instrument_id", "") or ""))
        name: str = _norm(str(device.get("instrument_name", "") or ""))
        if code:
            by_code.setdefault(code, []).append(device)
        if name:
            by_name.setdefault(name, []).append(device)
    return by_code, by_name


def _name_hits(
    by_name: Dict[str, List[Dict[str, str]]], names: List[str]
) -> List[Dict[str, str]]:
    """按名称（可含别名）在报告索引中取命中的仪器，按仪器键去重保序"""
    hits: List[Dict[str, str]] = []
    seen: Set[str] = set()
    for name in names:
        for device in by_name.get(name, []):
            label: str = _device_label(device)
            dedupe_key: str = _device_key_of(device) or f"label:{label}"
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            hits.append(device)
    return hits


def _audit_rows(
    org_dev: List[Dict[str, str]],
    rpt_dev: List[Dict[str, str]],
    alias_map: Optional[Dict[str, List[str]]] = None,
) -> List[Dict[str, str]]:
    """以原始记录侧为主侧逐台核对：报告中不存在、或同编号名称不同 → 不一致

    报告侧有、原始记录侧没有的仪器不产生任何明细（不判定、不计数）。
    """
    aliases: Dict[str, List[str]] = alias_map or {}
    by_code, by_name = _report_index(rpt_dev)
    rows: List[Dict[str, str]] = []
    for device in org_dev:
        key: str = _device_key_of(device)
        code: str = _norm(str(device.get("instrument_id", "") or ""))
        name: str = _norm(str(device.get("instrument_name", "") or ""))
        names: List[str] = list(aliases.get(key, []))
        if name and name not in names:
            names.append(name)
        org_text: str = _device_label(device)
        if not code and not names:
            continue

        if code:
            candidates: List[Dict[str, str]] = by_code.get(code, [])
            if candidates:
                report_names: Set[str] = {
                    _norm(str(item.get("instrument_name", "") or "")) for item in candidates
                }
                report_names.discard("")
                # 任一侧没写名称 → 名称无法比对，判待确认（只核编号）
                if not report_names or not names:
                    rows.append(
                        {
                            "rptReviewValue": _device_labels(candidates),
                            "originReviewValue": org_text,
                            "subStatus": _SUB_PENDING,
                            "summary": (
                                f"同一编号仪器任一侧未填写名称，无法比对名称，请人工确认："
                                f"原始记录为「{org_text}」，报告为「{_device_labels(candidates)}」"
                            ),
                        }
                    )
                    continue
                if any(value in report_names for value in names):
                    # 编号与名称均命中 → 一致项同样逐台列出（以原始记录侧为主，不做差异压缩）
                    rows.append(
                        {
                            "rptReviewValue": _device_labels(candidates),
                            "originReviewValue": org_text,
                            "subStatus": _SUB_SAME,
                            "summary": f"原始记录登记仪器「{org_text}」与报告台账一致",
                        }
                    )
                    continue
                # 编号命中但名称不一致 → 不一致，且必须明示「名称不一致」，不得误报为「未登记」
                rows.append(
                    {
                        "rptReviewValue": _device_labels(candidates),
                        "originReviewValue": org_text,
                        "subStatus": _SUB_DIFF,
                        "summary": (
                            f"原始记录登记仪器「{org_text}」，报告中同编号仪器为"
                            f"「{_device_labels(candidates)}」，名称不一致，请人工确认"
                        ),
                    }
                )
                continue
            name_hits: List[Dict[str, str]] = _name_hits(by_name, names)
            if name_hits:
                rows.append(
                    {
                        "rptReviewValue": _device_labels(name_hits),
                        "originReviewValue": org_text,
                        "subStatus": _SUB_DIFF,
                        "summary": (
                            f"原始记录登记仪器「{org_text}」，报告中同名仪器为"
                            f"「{_device_labels(name_hits)}」，编号不一致"
                        ),
                    }
                )
                continue
            rows.append(
                {
                    "rptReviewValue": "",
                    "originReviewValue": org_text,
                    "subStatus": _SUB_DIFF,
                    "summary": f"原始记录登记了仪器「{org_text}」，报告中未登记该仪器",
                }
            )
            continue

        name_hits = _name_hits(by_name, names)
        if name_hits:
            # 原始记录未写编号 → 编号无法比对，判待确认
            rows.append(
                {
                    "rptReviewValue": _device_labels(name_hits),
                    "originReviewValue": org_text,
                    "subStatus": _SUB_PENDING,
                    "summary": (
                        f"原始记录未填写仪器编号，无法比对编号，请人工确认：原始记录为「{org_text}」，"
                        f"报告同名仪器为「{_device_labels(name_hits)}」"
                    ),
                }
            )
            continue
        rows.append(
            {
                "rptReviewValue": "",
                "originReviewValue": org_text,
                "subStatus": _SUB_DIFF,
                "summary": f"原始记录登记了仪器「{org_text}」（未写编号），报告中未登记该仪器",
            }
        )
    return rows


def _with_index(rows: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """给明细补 1-based index（字段顺序：index / rptReviewValue / originReviewValue / subStatus / summary）"""
    details: List[Dict[str, Any]] = []
    for offset, row in enumerate(rows, start=1):
        details.append(
            {
                "index": offset,
                "rptReviewValue": str(row.get("rptReviewValue", "") or "").strip(),
                "originReviewValue": str(row.get("originReviewValue", "") or "").strip(),
                "subStatus": str(row.get("subStatus", "") or "").strip() or _SUB_PENDING,
                "summary": str(row.get("summary", "") or "").strip(),
            }
        )
    return details


def _pending_details(summary: str) -> List[Dict[str, Any]]:
    """单条待确认明细（数据缺失无法比对，原因写入 summary）"""
    return _with_index(
        [
            {
                "rptReviewValue": "",
                "originReviewValue": "",
                "subStatus": _SUB_PENDING,
                "summary": summary,
            }
        ]
    )


def _compare_details(
    org_dev: List[Dict[str, str]],
    rpt_dev: List[Dict[str, str]],
    alias_map: Optional[Dict[str, List[str]]] = None,
) -> List[Dict[str, Any]]:
    """单份原始记录的仪器明细：有不一致则逐台列出（主侧为原始记录），全部一致时汇总一条"""
    rows: List[Dict[str, str]] = _audit_rows(org_dev, rpt_dev, alias_map)
    if rows:
        return _with_index(rows)
    org_text: str = _device_labels(org_dev)
    return _with_index(
        [
            {
                "rptReviewValue": org_text,
                "originReviewValue": org_text,
                "subStatus": _SUB_SAME,
                "summary": f"该份原始记录登记的 {len(org_dev)} 台仪器均与报告一致：{org_text}",
            }
        ]
    )


def _empty_details(file_data: Dict[str, Any], rpt_dev: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """原始记录侧没有仪器时的处理（全量列出：任何情况都产出一条说明行）

    - 原文含仪器栏位但未抽取到 → 数据缺失无法比对，产出「待确认」明细
    - 无该栏位 / 栏位为空 / 两侧均无数据 → 产出一条「一致」说明行（未参与比对，不改变结论）
    """
    states: Any = file_data.get("fieldState")
    state: str = ""
    if isinstance(states, dict):
        state = str(states.get("equipment", "") or "")
    if state == "value":
        return _pending_details(_EMPTY_NOT_EXTRACTED)
    _ = rpt_dev
    if state == "blank":
        return _with_index(
            [
                {
                    "rptReviewValue": "",
                    "originReviewValue": "",
                    "subStatus": _SUB_SAME,
                    "summary": "该份原始记录仪器栏位为空，未参与比对",
                }
            ]
        )
    return _with_index(
        [
            {
                "rptReviewValue": "",
                "originReviewValue": "",
                "subStatus": _SUB_SAME,
                "summary": "该份原始记录无仪器栏位，未参与比对",
            }
        ]
    )


def _item_status(details: List[Dict[str, Any]]) -> str:
    """文件项结论：存在不一致 → 不通过；存在待确认 → 待确认；否则通过"""
    has_pending: bool = False
    for row in details:
        sub_status: str = str(row.get("subStatus", "") or "")
        if sub_status == _SUB_DIFF:
            return _STATUS_FAIL
        if sub_status == _SUB_PENDING:
            has_pending = True
    return _STATUS_PENDING if has_pending else _STATUS_PASS


def _file_item(details: List[Dict[str, Any]]) -> Dict[str, Any]:
    """组装单个原始记录文件的结论（itemStatus + details）"""
    return {"itemStatus": _item_status(details), "details": details}


def _audit_single(rpt_dev: List[Dict[str, Any]], file_data: Dict[str, Any]) -> Dict[str, Any]:
    """对单份原始记录做仪器一致性审核：先做文件内去重，再以本份仪器为主侧逐台核对报告"""
    org_dev: List[Dict[str, Any]]
    alias_map: Dict[str, List[str]]
    org_dev, alias_map = _dedupe_in_file(_device_list(file_data.get("equipment")))

    if not org_dev:
        return _file_item(_empty_details(file_data, rpt_dev))
    return _file_item(_compare_details(org_dev, rpt_dev, alias_map))


def rpt_instrument_audit_node(
    state: RptInstrumentAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptInstrumentAuditOutput:
    """
    title: 原始记录仪器一致性审核
    desc: 以原始记录文件为主侧，逐份核对每份原始记录文件抽到的仪器设备是否在报告中存在且名称一致：① 比对粒度——按文件逐份独立审核，各份结论互不参考、互不补全，单份文件内按「编号优先、无编号退回名称」去重（不跨文件去重，同一台仪器在多份文件出现则各份各自判定）；② 判定规则——原始记录侧每台仪器到报告清单中查找：编号命中且名称（归一化后，仅格式层：去空白/全角转半角/括号统一/裁首尾孤立括号/大写）严格相等 → 一致；同编号名称不同（含简称、型号混写）→ 不一致；编号未命中但报告有同名仪器（编号不同或未写编号）→ 不一致；编号与名称都未命中 → 不一致；任一侧未填写名称、或原始记录未填写编号等「字段有栏位但值缺失」导致无法比对的情形 → 待确认；③ 报告侧有、原始记录侧没有的仪器不判定、不计数、不输出任何明细（以原始记录侧为准）；④ **明细全量列出**：原始记录侧每台仪器逐台产出一行，与报告一致的同样列出（不压缩差异）；同一编号在单份文件内合并为一台，名称位展示原文登记的全部名称（名称A/名称B），不丢原文名称；⑤ 原始记录侧没有仪器时仍产出说明行——原文含仪器栏位但未抽取到数据判待确认，无该栏位/栏位为空/两侧均无数据产出一条「未参与比对」说明行（结论一致，不制造问题）；⑥ 无效文件（valid=False）产出一条待确认说明行并保留 fileIndex/fileName（注明未执行审核），不再静默跳过；⑦ 未提供任何原始记录时产出一条说明行（fileIndex=0、待确认），fileItem 不为空；输出 originDevAudit（JSON 字符串：label + status(各份最差：不通过>待确认>通过) + fileItem[{fileIndex,fileName,itemStatus,details[{index,rptReviewValue,originReviewValue,subStatus,summary}]}]），rptReviewValue 为报告侧「名称（编号）」、originReviewValue 为原始记录侧「名称（编号）」，subStatus 取值为 一致/不一致/待确认，status/itemStatus 取值为 通过/不通过/待确认；比对为纯确定性逻辑，不调用大模型
    """
    _ = config, runtime

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    rpt_dev: List[Dict[str, str]] = _device_list(report_data.get("equipment"))

    items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not items:
        logger.info("仪器一致性审核：未提供原始记录结构化数据，产出说明行并标记待确认（未执行审核）")
        absent_item: Dict[str, Any] = {
            "fileIndex": 0,
            "fileName": "",
            "itemStatus": _STATUS_PENDING,
            "details": _pending_details("未提供原始记录文件，未参与仪器一致性比对，请人工确认"),
        }
        payload_absent: str = build_grouped_result(_LABEL, [absent_item], default_status=_STATUS_PENDING)
        return RptInstrumentAuditOutput(originDevAudit=payload_absent)

    file_items: List[Dict[str, Any]] = []
    for item in items:
        if not item.valid:
            logger.info(
                "第 %s 份原始记录无效（%s），未执行仪器一致性审核，保留说明行",
                item.fileIndex,
                item.validReason or "未说明原因",
            )
            file_items.append(
                {
                    "fileIndex": item.fileIndex,
                    "fileName": item.fileName,
                    "itemStatus": "",
                    "details": _pending_details(
                        f"该份原始记录无效（{item.validReason or '未说明原因'}），未执行仪器一致性审核，请人工确认"
                    ),
                }
            )
            continue
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        conclusion: Dict[str, Any] = _audit_single(rpt_dev, file_data)
        conclusion["fileIndex"] = item.fileIndex
        conclusion["fileName"] = item.fileName
        file_items.append(conclusion)

    payload: str = build_grouped_result(_LABEL, file_items, default_status=_STATUS_PENDING)
    logger.info(
        "仪器一致性审核完成：报告仪器 %d 台，审核 %d 份，各份结论 %s",
        len(rpt_dev),
        len(file_items),
        [row.get("itemStatus") for row in file_items],
    )
    return RptInstrumentAuditOutput(originDevAudit=payload)

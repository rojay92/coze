"""审核节点：原始记录内容格式审核（对每份原始记录文件逐份审核，结果按文件分组）"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import (
    OriginBaseDataItem,
    OriginFormatAuditInput,
    OriginFormatAuditOutput,
    OriginRecordText,
)
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes.format_audit_node import _infer_type, _normalize_match
from graphs.nodes._doc_text_cache import read_doc_text
from graphs.nodes._file_item import build_grouped_result
from graphs.nodes._audit_item_schema import read_items, to_payload
from graphs.nodes._audit_utils import parse_json_payload, read_invalid_origin_indices
from graphs.nodes._validity_flag import origin_missing
from graphs.nodes._evidence_guard_helper import drop_absent_blank_items
from graphs.nodes._continuity_restore_guard import drop_restorable_continuity_items

logger = logging.getLogger(__name__)

STATUS_PASS = "通过"
STATUS_FAIL = "不通过"
STATUS_PENDING = "待确认"
STATUS_INVALID = "不合规"

_STATUS_ALIASES: Tuple[Tuple[str, str], ...] = (
    ("无效原始记录", STATUS_PENDING),
    ("无效", STATUS_PENDING),
    ("不合规", STATUS_INVALID),
    ("不通过", STATUS_FAIL),
    ("未通过", STATUS_FAIL),
    ("待确认", STATUS_PENDING),
    ("无法确认", STATUS_PENDING),
    ("无法判定", STATUS_PENDING),
    ("需确认", STATUS_PENDING),
    ("通过", STATUS_PASS),
)

MAX_TEXT_CHARS = 20000
MAX_DATA_CHARS = 4000

# 输出变量 originContextAudit 的固定标签（输出变量属性）
_LABEL: str = "原始记录内容审核"


def _normalize_status(value: Any, has_items: bool) -> str:
    """status 归一：不合规 / 不通过 / 待确认 / 通过"""
    text = str(value or "").strip()
    for keyword, normalized in _STATUS_ALIASES:
        if keyword in text:
            return normalized
    if has_items:
        return STATUS_FAIL
    return STATUS_PASS


def _build_items(payload: Any) -> List[Dict[str, Any]]:
    """归一审核条目，仅保留有效项并重建连续编号"""
    items: List[Dict[str, Any]] = []
    for raw in read_items(payload):
        match = _normalize_match(raw.get("match"))
        if match == STATUS_PASS:
            continue
        field = str(raw.get("field", "") or "").strip()
        summary = str(raw.get("summary", "") or "").strip()
        if not field and not summary:
            continue
        type_name = str(raw.get("type", "") or "").strip()
        if not type_name:
            type_name = _infer_type(field, summary)
        items.append(
            {
                "aNo": len(items) + 1,
                "field": field or "未命名字段",
                "match": match,
                "summary": summary or f"{field}不符合规范要求",
                "type": type_name,
            }
        )
    return items


def _audit_single(
    ctx: Context,
    config: RunnableConfig,
    state: OriginFormatAuditInput,
    record: OriginRecordText,
    origin_data: Dict[str, Any],
) -> Tuple[str, List[Dict[str, Any]], bool]:
    """审核单份原始记录，返回 (结论, 条目, 是否判定为无效原始记录文件)"""
    text: str = read_doc_text(record.fileText).strip()
    up_params: Dict[str, Any] = {
        "fileNames": record.fileName or "未提供",
        "lyName": str(state.lyName or "").strip() or "未提供",
        "testName": str(state.testName or "").strip() or "未提供",
        "originData": json.dumps(origin_data, ensure_ascii=False)[:MAX_DATA_CHARS],
        "originText": text[:MAX_TEXT_CHARS],
    }

    try:
        result: Dict[str, Any] = call_review_llm(ctx, config, up_params)
    except Exception:  # noqa: BLE001 - 单份失败只影响该份
        logger.exception("第 %d 份原始记录内容格式审核调用大模型失败", record.fileIndex)
        return STATUS_PENDING, [], False

    raw_items = read_items(result)
    items = _build_items(result)
    # 缺失类幻觉拦截：栏位标签在该份原文中根本不存在（absent）却被判「存在但空白」
    # → 统一口径不判定，剔除；标签真实存在的 blank 条目保留判不通过
    items, dropped_absent = drop_absent_blank_items(items, text)
    if dropped_absent:
        logger.info(
            "第 %d 份原始记录剔除 %d 条缺失类幻觉条目（栏位在原文不存在，按 absent 不判定）：%s",
            record.fileIndex,
            len(dropped_absent),
            [str(row.get("field", "") or "") for row in dropped_absent],
        )
    # 折行/跨页拆分伪影拦截：能唯一还原为完整编号的，按内容连续处理（静默，不出条目）
    items, dropped_restored = drop_restorable_continuity_items(items, text)
    if dropped_restored:
        logger.info(
            "第 %d 份原始记录剔除 %d 条折行/跨页伪影条目（已还原为完整值）：%s",
            record.fileIndex,
            len(dropped_restored),
            dropped_restored,
        )
    raw_status = str(result.get("status", "") or "").strip()
    overall = str(result.get("overall_summary", "") or "").strip()
    invalid_file = (
        any(
            "无效原始记录" in f"{raw.get('type', '')}{raw.get('summary', '')}"
            for raw in raw_items
        )
        or ("无效原始记录" in raw_status)
        or ("无效原始记录" in overall)
    )
    status = _normalize_status(raw_status, bool(items))
    # 不合规统一归并为不通过（对外不再出现「不合规」）
    if status == STATUS_INVALID:
        status = STATUS_FAIL
    if invalid_file:
        # 无效原始记录文件缺少检测数据，本份无法审核 → 待确认（有效性标记仍由 InvalidOrigin 承载）
        status = STATUS_PENDING
        items = []
        logger.info(
            "第 %d 份原始记录判定为无效原始记录文件（缺少检测数据），本份审核结论判待确认",
            record.fileIndex,
        )
    elif not items:
        # 不通过条目被全部剔除（或本就为空）时，结论不得仍为不通过
        status = STATUS_PASS if status != STATUS_PENDING else STATUS_PENDING
    payload_details: List[Dict[str, Any]] = to_payload(items, status, _LABEL).get("details", [])
    if any(str(row.get("subStatus", "")) == STATUS_FAIL for row in payload_details):
        status = STATUS_FAIL
    elif status == STATUS_PASS and any(
        str(row.get("subStatus", "")) == STATUS_PENDING for row in payload_details
    ):
        status = STATUS_PENDING
    return status, items, invalid_file


def origin_format_audit_node(
    state: OriginFormatAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OriginFormatAuditOutput:
    """
    title: 原始记录内容格式审核
    desc: 对 originTexts 中的每一份原始记录文件分别单独审核（一份文件一次大模型调用，结果不跨文件合并），逐份审核基本信息完整性、检测数据完整性、记录规范性（编号/划改/签名/页码/表格/有效数字）及错别字与语言逻辑；文件无检测数据与样品信息时判定为「无效原始记录文件」（该份审核结论判待确认，有效性标记仍由 InvalidOrigin 承载）；没有原始记录时 originContextAudit 输出空、InvalidOrigin 输出 {"status":"1","message":"未获取到原始记录"} 且不含 fileItem；有原始记录时 InvalidOrigin 为 {"status":"0","message":"正常","fileItem":[{"fileIndex":序号,"fileName":名称,"itemStatus":"0"|"1","itemMessage":""|"原始记录无效"}]}，顶层 status=0 表示已获取到文件（无论里面有没有有效文件），文件有效性只看子项 itemStatus（0=正常 / 1=无效），全部无效同样是 status=0 + 全部 itemStatus=1。输出 originContextAudit（JSON 字符串：{"label":"原始记录内容审核","status":各份最差,"fileItem":[{"fileIndex":文件序号,"fileName":文件名称,"itemStatus":该份结论,"details":[{"index":序号,"reviewContent":审核内容,"reviewValue":值,"subStatus":"通过/不通过/待确认","summary":说明}]}]}；status/itemStatus 取值为 通过/不通过/待确认，各份取最差（不通过>待确认>通过），未提供有效原始记录时输出待确认且 fileItem 为空）
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 上游（原始记录侧抽取汇聚节点）已定稿原始记录有效性：未获取到文件时不审核，原样透传标记
    # status=0 表示已获取到文件（有效性看 fileItem.itemStatus：0=正常 / 1=无效），全部无效时会走下方「无有效记录」分支
    if origin_missing(state.InvalidOrigin):
        logger.warning("未获取到原始记录（InvalidOrigin.status=1），原始记录内容格式审核未执行，判待确认")
        missing_payload: Dict[str, Any] = {
            "label": _LABEL,
            "status": STATUS_PENDING,
            "fileItem": [],
            "reason": "未获取到原始记录，未执行内容格式审核，请人工确认",
        }
        return OriginFormatAuditOutput(
            originContextAudit=json.dumps(missing_payload, ensure_ascii=False),
            InvalidOrigin=state.InvalidOrigin,
        )
    invalid_indexes: List[int] = read_invalid_origin_indices(state.InvalidOrigin)

    records: List[OriginRecordText] = [
        item
        for item in (state.originTexts or [])
        if item.hasText and item.fileIndex not in invalid_indexes
    ]
    if not records:
        logger.info("未提供有效原始记录，原始记录内容格式审核未执行，结论判待确认")
        absent_payload: Dict[str, Any] = {
            "label": _LABEL,
            "status": STATUS_PENDING,
            "fileItem": [],
            "reason": "未提供有效原始记录，未执行内容格式审核，请人工确认",
        }
        return OriginFormatAuditOutput(
            originContextAudit=json.dumps(absent_payload, ensure_ascii=False),
            InvalidOrigin=state.InvalidOrigin or '{"status": "1", "message": "未获取到原始记录"}',
        )

    base_map: Dict[int, Dict[str, Any]] = {}
    for item in state.originBaseData or []:
        if isinstance(item, OriginBaseDataItem):
            base_map[item.fileIndex] = item.fileData if isinstance(item.fileData, dict) else {}

    file_items: List[Dict[str, Any]] = []
    valid_items: List[Dict[str, Any]] = []
    for record in records:
        origin_data: Dict[str, Any] = base_map.get(record.fileIndex, {})
        status, items, invalid_file = _audit_single(ctx, config, state, record, origin_data)
        valid_items.append(
            {
                "fileIndex": record.fileIndex,
                "fileName": record.fileName,
                "itemStatus": "1" if invalid_file else "0",
                # 仅在无效时固定给出原因，正常时为空串
                "itemMessage": "原始记录无效" if invalid_file else "",
            }
        )
        details_obj: Dict[str, Any] = to_payload(items, status, _LABEL)
        file_items.append(
            {
                "fileIndex": record.fileIndex,
                "fileName": record.fileName,
                "itemStatus": status,
                "details": details_obj.get("details", []),
            }
        )

    payload: str = build_grouped_result(_LABEL, file_items)
    logger.info(
        "原始记录内容格式审核完成：共 %d 份，各份结论 %s",
        len(file_items),
        [row.get("itemStatus") for row in file_items],
    )
    invalid_group: Dict[str, Any] = {
        # 走到这里说明已获取到原始记录文件，顶层 status 恒为 0（正常）；文件有效性只在子项 itemStatus 体现
        "status": "0",
        "message": "正常",
        "fileItem": valid_items,
    }
    return OriginFormatAuditOutput(
        originContextAudit=payload,
        # 有效性标记以上游定稿值为准（本节点不再二次判定），上游缺失时回退本节点判定结果
        InvalidOrigin=state.InvalidOrigin or json.dumps(invalid_group, ensure_ascii=False),
    )

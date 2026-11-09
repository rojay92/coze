"""审核节点：原始记录内容格式审核（含错别字与语言逻辑审核）"""
import json
import logging
import os
from typing import Any, Dict, List, Tuple
from urllib.parse import unquote, urlparse

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import OriginFormatAuditInput, OriginFormatAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes.format_audit_node import _infer_type, _normalize_match
from graphs.nodes._doc_text_cache import read_doc_text, read_doc_texts
from graphs.nodes._audit_utils import origin_text_available
from graphs.nodes._audit_item_schema import read_items, to_payload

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


def _file_names(urls: List[str]) -> str:
    """从文件 URL 列表提取文件名（用于回填 file_name）"""
    names: List[str] = []
    for url in urls:
        text = str(url or "").strip()
        if not text:
            continue
        path = urlparse(text).path or text
        name = os.path.basename(unquote(path)).strip()
        if name:
            names.append(name)
    return "、".join(names)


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
    """归一审核条目，仅保留有效项并重建连续编号

    兼容模型返回新结构 details[index/reviewContent/reviewValue/subStatus] 与历史结构
    non_compliant_items[aNo/field/type/match]。
    """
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


def _payload(file_name: str, status: str, items: List[Dict[str, Any]]) -> str:
    """组装输出 JSON 字符串：label + fileName + status(仅通过/不通过) + details"""
    base = to_payload(items, status, _LABEL)
    data: Dict[str, Any] = {
        "label": base["label"],
        "fileName": file_name,
        "status": base["status"],
        "details": base["details"],
    }
    return json.dumps(data, ensure_ascii=False)


def origin_format_audit_node(
    state: OriginFormatAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OriginFormatAuditOutput:
    """
    title: 原始记录内容格式审核
    desc: 对原始记录全文审核基本信息完整性、检测数据完整性、记录规范性（编号/划改/签名/页码/表格/有效数字）及错别字与语言逻辑；文件无检测数据与样品信息时判定为「无效原始记录文件」（不再判不合规，结论按通过处理）；没有原始记录或原始记录全部无效时直接跳过，originContextAudit 输出空、InvalidOrg 标记为 0。输出 originContextAudit（JSON 字符串：{"label":"原始记录内容审核","fileName":原始记录文件名称,"status":"通过/不通过","details":[{"index":序号,"reviewContent":审核内容,"reviewValue":审核内容的值,"subStatus":"通过/不通过","summary":说明}]}）
    integrations: 大语言模型
    """
    ctx = runtime.context

    texts: List[str] = []
    for text in read_doc_texts(state.originTexts):
        if isinstance(text, str) and text.strip():
            texts.append(text.strip())

    file_name = _file_names(
        [str(getattr(item, "url", "") or "") for item in (state.orginfiles or [])]
    )

    origin_data: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}
    text_all = "\n\n".join(texts)
    origin_valid = origin_text_available(texts, origin_data)

    if not origin_valid:
        logger.info("未提供有效原始记录，跳过原始记录内容格式审核且不输出结果")
        return OriginFormatAuditOutput(
            originContextAudit="",
            InvalidOrg='{"status": "0"}',
        )

    up_params: Dict[str, Any] = {
        "fileNames": file_name or "未提供",
        "lyName": str(state.lyName or "").strip() or "未提供",
        "testName": str(state.testName or "").strip() or "未提供",
        "originData": json.dumps(origin_data, ensure_ascii=False)[:MAX_DATA_CHARS],
        "originText": text_all[:MAX_TEXT_CHARS],
    }

    try:
        result: Dict[str, Any] = call_review_llm(ctx, config, up_params)
    except Exception as exc:
        logger.exception("原始记录内容格式审核调用大模型失败")
        return OriginFormatAuditOutput(
            originContextAudit=_payload(file_name, STATUS_PENDING, []),
            InvalidOrg='{"status": "0"}',
        )

    raw_items = read_items(result)
    items = _build_items(result)
    raw_status = str(result.get("status", "") or "").strip()
    overall = str(result.get("overall_summary", "") or "").strip()
    # 无效原始记录：模型可在 details 中以 reviewValue=无效原始记录 标注，也兼容历史 status/overall_summary 写法
    invalid_file = (
        any(
            "无效原始记录" in f"{raw.get('type', '')}{raw.get('summary', '')}"
            for raw in raw_items
        )
        or ("无效原始记录" in raw_status)
        or ("无效原始记录" in overall)
    )
    status = _normalize_status(raw_status, bool(items))
    if invalid_file:
        status = STATUS_PENDING
        items = []
        logger.info(
            "原始记录内容格式审核：判定为无效原始记录文件（缺少检测数据与样品信息），结论按通过处理"
        )
    if status == STATUS_PASS and items:
        status = STATUS_FAIL

    invalid_org = (
        '{"status": "0"}' if (status == STATUS_INVALID or invalid_file) else '{"status": "1"}'
    )
    return OriginFormatAuditOutput(
        originContextAudit=_payload(file_name, status, items),
        InvalidOrg=invalid_org,
    )

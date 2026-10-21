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
from graphs.nodes._audit_utils import has_content

logger = logging.getLogger(__name__)

STATUS_PASS = "通过"
STATUS_FAIL = "不通过"
STATUS_PENDING = "待确认"
STATUS_INVALID = "不合规"

_STATUS_ALIASES: Tuple[Tuple[str, str], ...] = (
    ("不合规", STATUS_INVALID),
    ("无效原始记录", STATUS_INVALID),
    ("无效", STATUS_INVALID),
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
    """归一 non_compliant_items，仅保留有效项并重建连续编号"""
    source = payload.get("non_compliant_items") if isinstance(payload, dict) else None
    if not isinstance(source, list):
        return []
    items: List[Dict[str, Any]] = []
    for raw in source:
        if not isinstance(raw, dict):
            continue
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


def _payload(file_name: str, status: str, items: List[Dict[str, Any]], overall: str) -> str:
    """组装输出 JSON 字符串"""
    data: Dict[str, Any] = {
        "file_name": file_name,
        "status": status,
        "non_compliant_items": items,
        "overall_summary": overall,
    }
    return json.dumps(data, ensure_ascii=False)


def origin_format_audit_node(
    state: OriginFormatAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OriginFormatAuditOutput:
    """
    title: 原始记录内容格式审核
    desc: 对原始记录全文审核基本信息完整性、检测数据完整性、记录规范性（编号/划改/签名/页码/表格/有效数字）及错别字与语言逻辑；文件无检测数据与样品信息时判定为无效原始记录（不合规）
    integrations: 大语言模型
    """
    ctx = runtime.context

    texts: List[str] = []
    for text in state.originTexts or []:
        if isinstance(text, str) and text.strip():
            texts.append(text.strip())

    file_name = _file_names(
        [str(getattr(item, "url", "") or "") for item in (state.orginfiles or [])]
    )

    origin_data: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}
    text_all = "\n\n".join(texts)
    origin_valid = len(text_all) >= 20 or has_content(origin_data)

    if not origin_valid:
        logger.warning("原始记录未解析出有效内容，无法进行内容格式审核")
        return OriginFormatAuditOutput(
            contexAudit=_payload(
                file_name,
                "无法判定",
                [],
                "原始记录未解析出有效内容，无法进行内容格式审核",
            ),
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
            contexAudit=_payload(
                file_name,
                STATUS_PENDING,
                [],
                f"原始记录内容格式审核调用大模型失败：{exc}",
            ),
            InvalidOrg='{"status": "0"}',
        )

    items = _build_items(result)
    status = _normalize_status(result.get("status"), bool(items))
    overall = str(result.get("overall_summary", "") or "").strip()
    if not overall:
        overall = f"共发现 {len(items)} 项非合规" if items else "原始记录内容格式符合规范要求"
    if status == STATUS_PASS and items:
        status = STATUS_FAIL

    invalid_org = '{"status": "0"}' if status == STATUS_INVALID else '{"status": "1"}'
    return OriginFormatAuditOutput(
        contexAudit=_payload(file_name, status, items, overall),
        InvalidOrg=invalid_org,
    )

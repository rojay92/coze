"""审核节点：报告文档内容格式审核（含错别字与语言逻辑审核）"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import FormatAuditInput, FormatAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)

# 非合规项问题类型枚举（与提示词约定一致）
TYPE_ENUM: Tuple[str, ...] = (
    "字段缺失",
    "字段不一致",
    "编号不一致",
    "页眉页脚异常",
    "页码异常",
    "章节缺失",
    "章节序号异常",
    "内容不连续",
    "格式异常",
    "错别字",
    "语句不通",
    "逻辑矛盾",
    "其他",
)

# 类型兜底推导规则：按顺序匹配 field+summary，命中即返回（模型未输出 type 时使用）
TYPE_RULES: List[Tuple[Tuple[str, ...], str]] = [
    (("错别字", "别字", "应为", "误写", "错写"), "错别字"),
    (("语句", "语病", "不通顺", "赘余", "重复"), "语句不通"),
    (("矛盾", "冲突", "不符", "前后不一"), "逻辑矛盾"),
    (("页眉", "页脚"), "页眉页脚异常"),
    (("页码",), "页码异常"),
    (("序号",), "章节序号异常"),
    (("章节",), "章节缺失"),
    (("不连续", "跳页", "跳号", "空白页", "重复页", "断裂"), "内容不连续"),
    (("格式", "字体", "字号", "排版", "行距", "乱码", "居中", "缩进"), "格式异常"),
    (("不一致", "不统一"), "字段不一致"),
    (("缺失", "缺少", "未填写", "未填", "为空", "空白"), "字段缺失"),
]


def _infer_type(field: str, summary: str) -> str:
    """模型未给出 type 时，按关键词推导问题类型"""
    text = f"{field}{summary}"
    if "编号" in text and ("不一致" in text or "不统一" in text):
        return "编号不一致"
    for keywords, type_name in TYPE_RULES:
        for keyword in keywords:
            if keyword in text:
                return type_name
    return "其他"


def _normalize_status(raw_status: Any, item_count: int) -> str:
    """归一化审核状态：存在非合规项即为不通过，否则按模型状态回落"""
    status = str(raw_status or "").strip()
    if item_count > 0:
        return "不通过"
    if status in ("通过", "不通过", "待确认"):
        return status
    return "待确认"


def _to_contex_payload(result: Dict[str, Any]) -> Dict[str, Any]:
    """将大模型审核结果转换为 rptContexAudit 结构化对象（non_compliant_items + status）"""
    items_raw = result.get("审核内容", [])
    items: List[Dict[str, Any]] = []
    if isinstance(items_raw, list):
        for raw in items_raw:
            if not isinstance(raw, dict):
                continue
            if str(raw.get("match", "") or "").strip() != "不通过":
                continue
            field = str(raw.get("field", "") or "").strip()
            if not field:
                field = str(raw.get("审核内容", "") or "").strip()
            if not field:
                field = "未命名审核项"
            summary = str(raw.get("summary", "") or "").strip()
            if not summary:
                summary = f"{field}不通过"
            type_name = str(raw.get("type", "") or "").strip()
            if type_name not in TYPE_ENUM:
                type_name = _infer_type(field, summary)
            items.append(
                {
                    "aNo": len(items) + 1,
                    "field": field,
                    "match": "不通过",
                    "summary": summary,
                    "type": type_name,
                }
            )
    return {
        "non_compliant_items": items,
        "status": _normalize_status(result.get("status"), len(items)),
    }


def format_audit_node(state: FormatAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> FormatAuditOutput:
    """
    title: 文档内容格式审核
    desc: 按"已解析文本 > 知识库 > 重新解析URL"的顺序获取报告内容，审核报告的文档内容与格式（页眉页脚、页码连续性、必要章节完整性、章节序号、章节编排逻辑、排版格式）以及错别字、语句通顺性、前后一致性等语言文字与逻辑问题；输出 rptContexAudit（JSON 字符串：non_compliant_items + status）。文档主解析只在 extract_inputs 节点执行一次。
    integrations: 大语言模型
    """
    ctx = runtime.context
    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )
    if not report_text.strip():
        logger.warning("文档内容格式审核：未获取到报告文本，按待确认返回")
        payload: Dict[str, Any] = {"non_compliant_items": [], "status": "待确认"}
        return FormatAuditOutput(rptContexAudit=json.dumps(payload, ensure_ascii=False))

    result = call_review_llm(ctx, config, {"reportText": report_text, "structured_data": state.reportData})
    payload = _to_contex_payload(result)
    logger.info(
        "文档内容格式审核完成: status=%s, 非合规项=%d",
        payload.get("status"),
        len(payload.get("non_compliant_items", [])),
    )
    return FormatAuditOutput(rptContexAudit=json.dumps(payload, ensure_ascii=False))

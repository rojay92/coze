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


_MATCH_FAIL_VALUES: Tuple[str, ...] = ("不通过", "未通过", "不符合", "不合格", "失败", "不一致", "否")
_MATCH_PASS_VALUES: Tuple[str, ...] = ("通过", "符合", "合格", "一致", "是")
_MATCH_PENDING_VALUES: Tuple[str, ...] = ("待确认", "无法判定", "无法确认", "部分一致")


def _normalize_match(value: Any) -> str:
    """match 归一：不通过 / 通过 / 待确认（兼容模型输出近义词与带括注写法）"""
    text = str(value or "").strip()
    if not text:
        return "待确认"
    if text in _MATCH_FAIL_VALUES:
        return "不通过"
    if text in _MATCH_PENDING_VALUES:
        return "待确认"
    if text in _MATCH_PASS_VALUES:
        return "通过"
    if any(word in text for word in ("不通过", "未通过", "不符合", "不合格", "不一致")):
        return "不通过"
    if any(word in text for word in ("待确认", "无法", "部分一致")):
        return "待确认"
    if any(word in text for word in ("通过", "符合", "合格", "一致")):
        return "通过"
    return "待确认"


def _normalize_status(raw_status: Any, item_count: int) -> str:
    """归一化审核状态：存在非合规项即为不通过，否则按模型状态回落"""
    raw_text = str(raw_status or "").strip()
    if item_count > 0:
        return "不通过"
    if not raw_text:
        return "待确认"
    status = _normalize_match(raw_text)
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
            if _normalize_match(raw.get("match")) != "不通过":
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


# 报告文本有效性的最小长度阈值（防止仅抽到页眉等零星字符被误判为有效报告）
MIN_VALID_TEXT_LEN = 20


def _has_structured_content(data: Any) -> bool:
    """判断结构化数据中是否存在有效内容（递归检查字典/列表/标量）"""
    if data is None:
        return False
    if isinstance(data, str):
        return bool(data.strip())
    if isinstance(data, dict):
        return any(_has_structured_content(value) for value in data.values())
    if isinstance(data, (list, tuple, set)):
        return any(_has_structured_content(value) for value in data)
    return bool(data)


def _report_valid(report_text: str, report_data: Any) -> bool:
    """报告是否「存在且有效」：文本长度达标或结构化抽取有有效字段"""
    if len(report_text.strip()) >= MIN_VALID_TEXT_LEN:
        return True
    return _has_structured_content(report_data)


def format_audit_node(state: FormatAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> FormatAuditOutput:
    """
    title: 报告文档内容格式审核
    desc: 先判定报告是否「存在且有效」（文本长度达标或结构化抽取有内容），输出 InvalidRpt（JSON 字符串：{"status":"1"} 有效 / {"status":"0"} 无效）；报告无效时跳过审核并返回「无法判定」。报告有效时按"已解析文本 > 知识库 > 重新解析URL"的顺序获取报告内容，审核文档内容与格式（页眉页脚、页码连续性、必要章节完整性、章节序号、章节编排逻辑、排版格式）以及错别字、语句通顺性、前后一致性等语言文字与逻辑问题，输出 rptContexAudit（JSON 字符串：non_compliant_items + status）。文档主解析只在 extract_inputs 节点执行一次。
    integrations: 大语言模型
    """
    ctx = runtime.context
    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )
    valid = _report_valid(report_text, state.reportData)
    invalid_flag = json.dumps({"status": "1" if valid else "0"}, ensure_ascii=False)
    if not valid:
        logger.warning(
            "文档内容格式审核：报告缺失或未解析出有效内容（文本 %d 字符），跳过审核",
            len(report_text.strip()),
        )
        payload: Dict[str, Any] = {"non_compliant_items": [], "status": "无法判定"}
        return FormatAuditOutput(
            rptContexAudit=json.dumps(payload, ensure_ascii=False),
            InvalidRpt=invalid_flag,
        )

    result = call_review_llm(ctx, config, {"reportText": report_text, "structured_data": state.reportData})
    payload = _to_contex_payload(result)
    logger.info(
        "文档内容格式审核完成: status=%s, 非合规项=%d",
        payload.get("status"),
        len(payload.get("non_compliant_items", [])),
    )
    return FormatAuditOutput(
        rptContexAudit=json.dumps(payload, ensure_ascii=False),
        InvalidRpt=invalid_flag,
    )

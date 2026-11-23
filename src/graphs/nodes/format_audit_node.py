"""审核节点：报告文档内容格式审核（含错别字与语言逻辑审核）"""
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import FormatAuditInput, FormatAuditOutput
from graphs.nodes._cover_flag import cover_enabled
from graphs.nodes._llm_helper import call_review_llm, safe_call_review_llm
from graphs.nodes._audit_utils import clip_for_llm  # noqa: F401 - 兼容历史引用
from graphs.nodes._number_claim_guard import (
    SEQUENCE_VERIFIED_KEY as _SEQUENCE_VERIFIED_KEY,
    guard_number_claims,
)
from graphs.nodes._anchor_helper import field_level_excerpt
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._issue_merge_helper import merge_language_items, normalize_page, slim_audit_items
from graphs.nodes._audit_item_schema import UNNAMED_FIELD, read_items
from graphs.nodes._audit_kind_group import build_content_audit_payload
from graphs.nodes._validity_flag import FLAG_NOT_FOUND, read_flag_status

# rptContentAudit 对外展示名（画布/汇总按 label 展示）
CONTENT_AUDIT_LABEL = "报告文档内容格式审核"
from graphs.nodes._evidence_guard_helper import (
    SEMANTIC_TYPES as _SEMANTIC_TYPES,
    detect_extraction_noise as _detect_extraction_noise,
    extract_rewrite_target as _extract_rewrite_target,
    has_empty_diff as _has_empty_diff,
    has_missing_hint as _has_missing_hint,
    has_rewrite_hint as _has_rewrite_hint,
    hit_signature_slot as _hit_signature_slot,
    is_rewrite_traceable as _is_rewrite_traceable,
    split_sub_issues as _split_sub_issues,
)
from graphs.nodes._layout_extract_helper import match_field
from graphs.nodes._field_assembler import field_state, match_target_field
from graphs.nodes._field_state import find_na_block, find_na_row, is_placeholder_value, label_row_keys
from graphs.nodes._extract_quality_helper import EMPTY_SLOT_PATTERNS
from graphs.nodes._table_grid_helper import page_text_of, row_numbers_in_text

logger = logging.getLogger(__name__)

# 回退模式（无分片结果时）输入瘦身的片段预算：开头 / 结尾 / 关键字段锚点窗口
FALLBACK_HEAD_CHARS = 8000
FALLBACK_TAIL_CHARS = 2000
FALLBACK_ANCHOR_CHARS = 12000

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
    # 页码/页眉页脚优先匹配：否则「不符/不一致」会先命中「逻辑矛盾/字段不一致」，
    # 使系统性同类异常脱离合并白名单而逐页罗列
    (("页码",), "页码异常"),
    (("页脚标", "总页数", "共Y页", "页序", "共y页"), "页码异常"),
    (("页眉", "页脚"), "页眉页脚异常"),
    (("错别字", "别字", "应为", "误写", "错写"), "错别字"),
    (("语句", "语病", "不通顺", "赘余", "重复"), "语句不通"),
    (("矛盾", "冲突", "不符", "前后不一"), "逻辑矛盾"),
    (("序号",), "章节序号异常"),
    (("章节",), "章节缺失"),
    (("不连续", "跳页", "跳号", "空白页", "重复页", "断裂"), "内容不连续"),
    (("格式", "字体", "字号", "排版", "行距", "乱码", "居中", "缩进"), "格式异常"),
    (("不一致", "不统一"), "字段不一致"),
    (("缺失", "缺少", "未填写", "未填", "为空", "空白"), "字段缺失"),
]


# 页眉页脚内容形式（“第X页 共Y页”/“共Y页 第X页”），用于识别页码/页眉页脚类问题
_PAGE_FOOTER_TEXT_RE = re.compile(r"共\s*\d+\s*页|第\s*\d+\s*页\s*共")
# 页号文本定位（“第226页”），与顺序类关键词组合时判定为页眉页脚问题
_PAGE_NO_TEXT_RE = re.compile(r"第\s*\d+\s*页")
# 顺序类关键词（页脚「第X页 共Y页」顺序差异本身不构成问题，但模型常把它当问题输出，
# 这类条目必须归入页眉页脚桶合并，不能逐页罗列）
_PAGE_ORDER_HINTS: Tuple[str, ...] = ("顺序错误", "顺序不符", "顺序颠倒", "排序错误", "页序")


def _is_page_scoped(field: str) -> bool:
    """field 是否指向页码/页眉页脚（含「第226页」这类纯页号定位写法）

    把「共N页」等形式正则限定在页范围字段内，避免正文类问题（如「报告共251页，缺少目录」）
    被误判为页眉页脚异常而错误合并。
    """
    name = (field or "").strip()
    if any(keyword in name for keyword in ("页码", "页眉", "页脚")):
        return True
    return bool(_PAGE_NO_TEXT_RE.fullmatch(name))


# 「只是在描述页脚标注书写先后」的条目关键词：提示词已明确这类差异不构成问题，
# 但模型仍可能输出，需在代码层兜底过滤，避免"合并成一条"仍带着顺序类措辞
_ORDER_ONLY_HINTS: Tuple[str, ...] = (
    "顺序错误",
    "顺序不符",
    "顺序颠倒",
    "顺序不规范",
    "顺序应为",
    "规范顺序",
    "排序错误",
    "先后顺序",
)

# 条目若同时含下列实质性问题词，则不属于「纯书写先后」条目，必须保留
_ORDER_SUBSTANTIVE_HINTS: Tuple[str, ...] = (
    "缺失",
    "缺少",
    "错位",
    "冲突",
    "跳号",
    "重号",
    "不连续",
    "空白页",
    "重复页",
    "总页数",
    "未标",
    "未设置",
)


def _is_footer_label_item(field: str, summary: str) -> bool:
    """判断是否为「页脚页码标注」类问题

    该类问题由确定性规则（_page_number_items/_page_missing_items）统一判定，
    模型侧同类条目一律丢弃，避免同一问题出现两套口径或逐页罗列。
    注意：页眉页脚**内容**问题（缺失/错位/冲突）不属于此列，必须保留模型结论。
    """
    text = f"{field}{summary}"
    if not _is_page_scoped(field):
        return False
    # 只丢弃「逐页罗列型」条目（规则已按正文页序统一判定）：
    # 形如「页脚标注第6页」「第6页 共250页」，避免同一问题两套口径；
    # 已按「共N处……」合并过的条目、总页数结论必须保留模型输出。
    if "页脚标" in text or "页码标注" in text:
        return True
    if _COUNTED_SUMMARY_RE.match(summary.strip()):
        return False
    return bool(_PAGE_FOOTER_TEXT_RE.search(text))


# 页码连续性类关键词：页码值、跳号/缺号/重号、缺页、空白页/重复页由确定性规则统一判定，
# 模型侧同类条目一律丢弃，避免同一处缺陷被规则与模型各报一条
_PAGE_CONTINUITY_HINTS: Tuple[str, ...] = (
    "跳号",
    "缺号",
    "跳页",
    "缺页",
    "重号",
    "页码不连续",
    "页码连续",
    "页序断裂",
    "页序不连续",
    "页序连续",
    "编号中断",
    "缺失页",
    "跳转至",
    "直接跳转",
)
# 页码「书写形式」白名单：这类矛盾规则判不了（拆断、格式、位置等），必须保留模型结论
_PAGE_FORM_HINTS: Tuple[str, ...] = (
    "拆断",
    "拆开",
    "断开",
    "截断",
    "续表",
    "衔接",
    "字号",
    "字体",
    "位置",
    "居中",
    "乱码",
    "排版",
    "空格",
    "格式",
    "书写",
    "偏移",
)


def _page_owner_flags(rule_items: List[Dict[str, Any]]) -> Dict[str, bool]:
    """规则是否已产出空白页/重复页结论（只有规则已判时，才丢弃模型同类条目）"""
    text = "".join(str(item.get("summary", "") or "") for item in rule_items)
    return {"blank": "空白页" in text, "duplicate": "重复页" in text}


def _is_page_continuity_item(
    field: str,
    summary: str,
    blank_owned: bool = False,
    duplicate_owned: bool = False,
) -> bool:
    """判断是否为「页码连续性/缺页/重号/空白页/重复页」类条目

    这类问题只有通读全文才能判定，统一由确定性规则（_page_number_items /
    _page_missing_items / _blank_duplicate_page_items）产出，模型侧条目丢弃，
    避免出现「页码标错」与「第N页缺失」两条同源结论。
    书写形式矛盾（拆断、格式、位置等）不在丢弃范围内。
    """
    text = f"{field}{summary}"
    page_scoped = _is_page_scoped(field) or bool(_PAGE_NO_TEXT_RE.search(text)) or "页码" in text or "页序" in text
    if not page_scoped:
        return False
    if any(hint in text for hint in _PAGE_FORM_HINTS):
        return False
    if any(hint in text for hint in _PAGE_CONTINUITY_HINTS):
        return True
    if "不连续" in text and "页" in text:
        return True
    if blank_owned and "空白页" in text:
        return True
    if duplicate_owned and "重复页" in text:
        return True
    return False


def _is_order_only_item(item: Dict[str, Any]) -> bool:
    """判断条目是否仅在描述页脚标注的书写先后差异（不构成不符合项）"""
    text = f"{item.get('field', '')}{item.get('summary', '')}"
    if not any(hint in text for hint in _ORDER_ONLY_HINTS):
        return False
    if any(hint in text for hint in _ORDER_SUBSTANTIVE_HINTS):
        return False
    return bool(_PAGE_NO_TEXT_RE.search(text)) or "页脚" in text or "页眉" in text


def _normalize_page_type(type_name: str) -> str:
    """把白名单外的页码/页眉页脚类 type 归一为枚举值（模型常输出「页眉页脚顺序错误」等）"""
    if "页眉" in type_name or "页脚" in type_name:
        return "页眉页脚异常"
    if "页码" in type_name:
        return "页码异常"
    return ""


def _infer_type(field: str, summary: str) -> str:
    """模型未给出 type 时，按关键词推导问题类型"""
    text = f"{field}{summary}"
    if "编号" in text and ("不一致" in text or "不统一" in text):
        return "编号不一致"
    # 页眉页脚内容形式（含总页数标注）与「页号 + 顺序」组合，优先判为页眉页脚问题，
    # 否则会被后面的「不符/不一致」抢走归入逻辑矛盾，脱离合并白名单
    if _is_page_scoped(field):
        if _PAGE_FOOTER_TEXT_RE.search(text):
            return "页眉页脚异常"
        if any(hint in text for hint in _PAGE_ORDER_HINTS) and _PAGE_NO_TEXT_RE.search(text):
            return "页眉页脚异常"
    for keywords, type_name in TYPE_RULES:
        for keyword in keywords:
            if keyword in text:
                return type_name
    return "其他"


_MATCH_FAIL_VALUES: Tuple[str, ...] = ("不通过", "未通过", "不符合", "不合格", "失败", "不一致", "否")
_MATCH_PASS_VALUES: Tuple[str, ...] = ("通过", "符合", "合格", "一致", "是")
_MATCH_PENDING_VALUES: Tuple[str, ...] = ("待确认", "无法判定", "无法确认", "部分一致")

# 内部状态字段名 → 用户可读名称，避免审核条目里出现 testData/reportData 这类变量名
_INTERNAL_FIELD_ALIASES: Tuple[Tuple[str, str], ...] = (
    ("testData", "检测数据"),
    ("reportData", "报告结构化数据"),
    ("coverData", "封面数据"),
    ("originRecordData", "原始记录结构化数据"),
    ("auxStructuredData", "原始记录补充数据"),
    ("qualifScopeData", "资质范围数据"),
    ("limsSealData", "印章数据"),
)


def _mask_internal_names(text: str) -> str:
    """把文本中的内部字段名替换为业务名称（不区分大小写匹配变量名写法）"""
    masked = text
    for alias, readable in _INTERNAL_FIELD_ALIASES:
        if alias in masked:
            masked = masked.replace(alias, readable)
    return masked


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


# ---------------------------------------------------------------------------
# 确定性规则检查：模型容易漏检的错别字、空引号、数量矛盾、页码异常
# ---------------------------------------------------------------------------

_TYPO_RULES: Tuple[Tuple[str, str], ...] = (
    ("异意", "异议"),
    ("盾钩井", "盾构井"),
    ("框加结构", "框架结构"),
    ("视光眼境店", "视光眼镜店"),
    ("框加", "框架"),
    ("眼境", "眼镜"),
    ("混泥土", "混凝土"),
    ("按装", "安装"),
    ("检侧", "检测"),
    ("鉴订", "鉴定"),
    ("坍落渡", "坍落度"),
    ("蜂窩", "蜂窝"),
)

_EMPTY_QUOTE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"[“\"][”\"]"),
    re.compile(r"[‘\'][’\']"),
)

# 空槽（空括号/空项）模式：模板占位未填、量值位为空，统一归「格式异常」而非「字段缺失」
# 只匹配高精度形态（承载位存在而内容为空），避免把正常句子误判成空槽
_EMPTY_SLOT_PATTERNS: Tuple[re.Pattern[str], ...] = EMPTY_SLOT_PATTERNS

_QTY_CONTRADICTION_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"共[^。；\n]{0,30}?(\d+)\s*(座|个|处|根|台|套|项)[^。；\n]{0,40}?包括[^。；\n]{0,40}?(\d+)\s*\2"),
    re.compile(r"包括[^。；\n]{0,40}?(\d+)\s*(座|个|处|根|台|套|项)[^。；\n]{0,40}?共[^。；\n]{0,30}?(\d+)\s*\2"),
)

_PAGE_MARKER_RE = re.compile(r"【第(\d+)页】")
_PAGE_LABEL_PAGE_FIRST_RE = re.compile(r"第\s*(\d+)\s*页\s*[，,、/]?\s*共\s*(\d+)\s*页")
_PAGE_LABEL_TOTAL_FIRST_RE = re.compile(r"共\s*(\d+)\s*页\s*[，,、/]?\s*第\s*(\d+)\s*页")
_PAGE_FRACTION_RE = re.compile(r"(?<!\d)(\d{1,4})\s*/\s*(\d{1,4})(?!\d)")
# 本机构报告页脚规范顺序：共Y页 第X页；如出现“第X页 共Y页”判为页眉页脚顺序错误

_CN_DIGITS: Dict[str, int] = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_TOTAL_FLOOR_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"共\s*(\d+|[零一二两三四五六七八九十]+)\s*层"),
    re.compile(r"(?:总层数|建筑层数|楼层总数|层数)[:：]?\s*(\d+|[零一二两三四五六七八九十]+)\s*层"),
    re.compile(r"地上\s*(\d+|[零一二两三四五六七八九十]+)\s*层"),
)
_FLOOR_NO_PATTERN = re.compile(r"楼层号[:：]?\s*(\d+|[零一二两三四五六七八九十]+)\s*层")


def _page_span_text(pages: List[int]) -> str:
    """把页码列表压缩为「2-247」「2、5、8-10」形式（正文页序）"""
    if not pages:
        return ""
    ordered = sorted(set(pages))
    ranges: List[str] = []
    start: int = ordered[0]
    prev: int = ordered[0]
    for value in ordered[1:]:
        if value == prev + 1:
            prev = value
            continue
        ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
        start = value
        prev = value
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
    return "、".join(ranges)


def _page_of(text: str, pos: int, offset: int = 0) -> str:
    """返回文本位置所在的正文页码（无页标记时返回“全文”）

    offset 为前置页数量（封面/声明/目录/签字表），正文页码 = 物理页序 - offset，
    与审核提示词「目录后第1页为正文第1页」的口径保持一致。
    """
    physical: int = 0
    for match in _PAGE_MARKER_RE.finditer(text, 0, max(pos, 0)):
        physical = int(match.group(1))
    if physical <= 0:
        return "全文"
    return f"第{max(physical - offset, 1)}页"


def _snippet(text: str, start: int, end: int, window: int = 30) -> str:
    """截取命中位置所在行，压缩空白后用于问题描述；无完整行时回退前后文窗口"""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    line = re.sub(r"\s+", " ", text[line_start:line_end]).strip()
    if line:
        return line[:160]
    left = max(0, start - window)
    right = min(len(text), end + window)
    return re.sub(r"\s+", " ", text[left:right]).strip()[:160]


def _rule_item(field: str, type_name: str, summary: str) -> Dict[str, str]:
    return {"field": field or "全文", "match": "不通过", "summary": summary, "type": type_name}


def _typo_items(text: str, offset: int = 0) -> List[Dict[str, str]]:
    """按内置错别字词表逐项扫描，避免模型漏检常见同音/形近字"""
    items: List[Dict[str, str]] = []
    spans: List[Tuple[int, int]] = []
    for wrong, right in sorted(_TYPO_RULES, key=lambda pair: len(pair[0]), reverse=True):
        for match in re.finditer(re.escape(wrong), text):
            span = (match.start(), match.end())
            if any(span[0] < end and start < span[1] for start, end in spans):
                continue
            spans.append(span)
            snippet = _snippet(text, match.start(), match.end())
            items.append(
                _rule_item(
                    _page_of(text, match.start(), offset),
                    "错别字",
                    f"“{snippet}”中“{wrong}”应为“{right}”",
                )
            )
    return items


def _empty_quote_items(text: str, offset: int = 0) -> List[Dict[str, str]]:
    """检测空引号/空括号，提示疑似内容漏填"""
    items: List[Dict[str, str]] = []
    for pattern in _EMPTY_QUOTE_PATTERNS:
        for match in pattern.finditer(text):
            snippet = _snippet(text, match.start(), match.end())
            items.append(
                _rule_item(
                    _page_of(text, match.start(), offset),
                    "格式异常",
                    f"“{snippet}”中出现空引号，疑似内容漏填",
                )
            )
    return items


_EMPTY_SLOT_FIELD = "空括号/空项"
_EMPTY_SLOT_TYPE = "格式异常"

# 段落名/章节名类 field：这类 field 配上「内容为空」措辞时属于口径漂移，不是字段缺失
_PARAGRAPH_FIELD_HINTS: Tuple[str, ...] = ("概况", "段落", "章节", "正文", "说明", "目录", "章节标题", "小节")
# 「内容空缺」类措辞：说明问题在句子/括号内的内容，而不在某个具体字段
_EMPTY_SLOT_SUMMARY_HINTS: Tuple[str, ...] = (
    "空括号", "括号内为空", "括号为空", "空项", "内容空缺", "空缺", "疑似内容漏填", "空白项", "未填写内容",
)
# 段落名类 field 判定为口径漂移时，summary 需同时出现「空」语义
_PARAGRAPH_EMPTY_HINTS: Tuple[str, ...] = ("为空", "空缺", "空括号", "空白", "未填", "漏填", "无内容")


def _empty_slot_items(text: str, offset: int = 0) -> List[Dict[str, str]]:
    """检测空括号/空项（模板占位未填、量值位为空）

    按提示词口径，这类问题属「格式异常（空括号/空项）」，不属于「字段缺失」；
    确定性检出可避免模型把它们误归为字段缺失。
    """
    items: List[Dict[str, str]] = []
    spans: List[Tuple[int, int]] = []
    for pattern in _EMPTY_SLOT_PATTERNS:
        for match in pattern.finditer(text):
            span = (match.start(), match.end())
            if any(span[0] < end and start < span[1] for start, end in spans):
                continue
            spans.append(span)
            snippet = _snippet(text, match.start(), match.end())
            items.append(
                _rule_item(
                    _EMPTY_SLOT_FIELD,
                    _EMPTY_SLOT_TYPE,
                    f"{_page_of(text, match.start(), offset)}“{snippet}”出现空括号/空项，疑似内容漏填",
                )
            )
    return items


def _is_empty_slot_evidence(field: str, summary: str) -> bool:
    """判断「字段缺失」条目是否其实是空括号/空项类问题（口径漂移）"""
    if any(hint in summary for hint in _EMPTY_SLOT_SUMMARY_HINTS):
        return True
    if not any(hint in field for hint in _PARAGRAPH_FIELD_HINTS):
        return False
    return any(hint in summary for hint in _PARAGRAPH_EMPTY_HINTS)


def _reclassify_missing_field_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把「空括号/空项」误归成「字段缺失」的条目改判为「格式异常」

    提示词 S11 口径：字段缺失只认“有字段标签/表格字段名、值为空”，field 必须是具体字段名；
    括号内空项、量值位为空属格式异常。模型漏网时由本函数兜底改判。
    """
    reclassified: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        type_name = str(item.get("type", "") or "").strip()
        field = str(item.get("field", "") or "").strip()
        summary = str(item.get("summary", "") or "").strip()
        if type_name != "字段缺失" or not _is_empty_slot_evidence(field, summary):
            reclassified.append(item)
            continue
        reclassified.append({**item, "type": _EMPTY_SLOT_TYPE, "field": _EMPTY_SLOT_FIELD})
    return reclassified


def _merge_empty_slot_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """空括号/空项按全篇合并为 1 条，避免同一段落的多处空槽各占一条"""
    group: List[Dict[str, Any]] = []
    merged: List[Dict[str, Any]] = []
    insert_at: Optional[int] = None
    for item in items:
        if str(item.get("field", "") or "").strip() != _EMPTY_SLOT_FIELD:
            merged.append(item)
            continue
        if insert_at is None:
            insert_at = len(merged)
        group.append(item)
    if not group:
        return items
    if len(group) == 1:
        merged.insert(insert_at if insert_at is not None else len(merged), {**group[0], "type": _EMPTY_SLOT_TYPE})
        return merged
    pages = _collect_page_refs(group)
    heads: List[str] = []
    for entry in group:
        head = str(entry.get("summary", "") or "").strip()
        if head and head not in heads:
            heads.append(head)
    empty_slot = {
        "field": _EMPTY_SLOT_FIELD,
        "match": "不通过",
        "type": _EMPTY_SLOT_TYPE,
        # 全量列出每处空项明细，不省略
        "summary": (
            f"共{len(group)}处空括号/空项{_page_ref_hint(pages)}"
            + (f"：{'；'.join(heads)}" if heads else "：模板占位未填写")
        ),
    }
    merged.insert(insert_at if insert_at is not None else len(merged), empty_slot)
    return merged


# 可做真假缺失交叉校验的类型：字段缺失 + 空括号/空项
_LAYOUT_CHECK_TYPES: Tuple[str, ...] = ("字段缺失",)
# 「整块占位」闸门：表格多行取值全为 / — 无，表示该栏不适用（如职业资格表整表无参与人员），
# 既不是字段缺失，也不是格式异常。该类型集合专收「格式异常/其他」——
# 「字段缺失」已有单行占位闸门（P0），不在此重复判定，避免同页无关占位块误吞真实漏填。
_NA_BLOCK_ITEM_TYPES: Tuple[str, ...] = ("格式异常", "其他")
# 条目描述里出现这些词，才认为它是在说「取值为空/占位符」，避免把真实版式问题卷进来
_NA_BLOCK_VALUE_HINTS: Tuple[str, ...] = (
    "为空", "空值", "斜杠", "未填", "空白", "占位", "无值", "空行",
)
# 块定位的语义提示词（块前若命中，可放宽表头特征要求）
_NA_BLOCK_LABEL_HINTS: Tuple[str, ...] = (
    "主要参与人员", "参与人员", "人员配置", "人员一览", "检测人员", "职业资格",
)
# 单个「整块占位」块允许的最大行数（超过多为分页导致的异常拼接，不自动剔除）
_NA_BLOCK_MAX_ROWS: int = 10
# 签字/签名/盖章类栏位：内容为手写或图片，文本层为空不代表未签，不得据此判「字段缺失」
_SIGNATURE_SLOT_KEYWORDS: Tuple[str, ...] = ("签字", "签名", "签署", "手签", "盖章", "签章")


def _is_signature_slot(item: Dict[str, Any]) -> bool:
    """条目是否指向签字/签名/盖章栏位（文本层无法判定是否已签）

    「检测鉴定人 / 审核人 / 签发人」等签署角色栏位在取值为空时同样属于该类：
    签字表整行单元格在文本层会被拆散，机器读不到不等于报告漏填。
    """
    type_name = str(item.get("type", "") or "").strip()
    if type_name not in _LAYOUT_CHECK_TYPES:
        return False
    text = f"{item.get('field', '') or ''}{item.get('summary', '') or ''}"
    return bool(_hit_signature_slot(text))
# 从空槽原文里提取「候选标签」：去掉标点与承接词，只留字段名主干
_SLOT_LABEL_STRIP_RE = re.compile(r"[\s，。；：、（）()【】\[\]“”\"'=]+")
_SLOT_LABEL_TAIL_WORDS: Tuple[str, ...] = ("约为", "约", "为", "是", "包括", "含", "详见", "如下", "共计", "合计", "全长", "总长")


def _slot_labels(item: Dict[str, Any]) -> List[str]:
    """从条目字段名与摘要引号原文中提取候选标签，用于到表格结构化字段表里查值"""
    field = str(item.get("field", "") or "").strip()
    summary = str(item.get("summary", "") or "").strip()
    candidates: List[str] = []
    if field and field not in (_EMPTY_SLOT_FIELD, "全文") and not any(hint in field for hint in _PARAGRAPH_FIELD_HINTS):
        candidates.append(field)
    for quoted in re.findall(r"“([^”]{1,40})”", summary):
        cleaned = _SLOT_LABEL_STRIP_RE.sub("", quoted)
        for tail in _SLOT_LABEL_TAIL_WORDS:
            if cleaned.endswith(tail) and len(cleaned) > len(tail):
                cleaned = cleaned[: -len(tail)]
                break
        if len(cleaned) >= 2:
            candidates.append(cleaned)
        # 括号型空槽（“（含 ）”）把括号内的字段名主干也纳入候选
        for inner in re.findall(r"[（(]([^（()）]{1,20})[）)]", quoted):
            inner_clean = _SLOT_LABEL_STRIP_RE.sub("", inner)
            if len(inner_clean) >= 2:
                candidates.append(inner_clean)
    return candidates


# 「对象名+列名」复合字段名的列名后缀：仪器设备表里模型常把「设备名+列名」整写成
# 字段名（如「地质锤型号」），而表头只有「型号」，需要拆出列名再做表头匹配/取值定位。
_COLUMN_SUFFIXES: Tuple[str, ...] = (
    "唯一性编号",
    "出厂编号",
    "仪器编号",
    "设备编号",
    "资产编号",
    "管理编号",
    "规格型号",
    "型号",
    "编号",
    "名称",
    "生产厂家",
    "精度",
    "量程",
    "数量",
)


def _label_object_name(label: str) -> str:
    """从「对象名+列名」形式的字段名里取出对象名（如「地质锤型号」→「地质锤」）"""
    text: str = str(label or "").strip()
    if not text:
        return ""
    for suffix in _COLUMN_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            head: str = text[: -len(suffix)].strip(" 　的")
            return head if len(head) >= 2 else ""
    return ""


def _label_variants(label: str) -> List[str]:
    """字段名的等价写法：原样 + 拆开合并写法后的各字段 + 去掉对象名前缀后的列名

    模型常把一条条目写成「地质锤型号、地质锤唯一性编号」这类合并字段名，
    而原文/表头里是分开的列，因此先按顿号/逗号/斜杠拆开，再补列名变体。
    """
    text: str = str(label or "").strip()
    if not text:
        return []
    variants: List[str] = []
    parts: List[str] = []
    for chunk in re.split(r"[、,，;；/|｜]+", text):
        cleaned: str = chunk.strip(" 　")
        if cleaned and cleaned not in parts:
            parts.append(cleaned)
    for part in parts or [text]:
        if part not in variants:
            variants.append(part)
        for suffix in _COLUMN_SUFFIXES:
            if part.endswith(suffix) and len(part) > len(suffix):
                if suffix not in variants:
                    variants.append(suffix)
                break
    return variants


def _placeholder_only_row(report_text: str, labels: List[str]) -> Tuple[str, str]:
    """判断「该字段所在的对象行」取值是否只有占位符（/ \\ ／ ＼ — - 无 等）

    仪器设备一览表在文本层常被拼成「地质锤   /   /」这样的行：本行确实填了值，
    只是取值为占位符，表示该设备无型号/无唯一性编号，不能判「字段缺失」。

    文本层形态由 PDF 抽取决定，可能是「一行多格」，也可能是「一格一行」
    （序号 / 设备名 / 型号 / 编号 / 数量 各占一行），甚至空格全丢（``地质锤//``）。
    统一走 :func:`graphs.nodes._field_state.find_na_row`：
    要求对象名所在行（含其下连续的纯取值单元格行）里至少 2 个占位符，
    且其间不夹杂任何真实取值，命中才抑制，避免放行真实漏填。
    """
    return find_na_row(report_text, labels)


def _is_na_block_candidate(item: Dict[str, Any]) -> bool:
    """条目是否在说「某块取值为空/占位符」，值得走「整块占位」闸门

    仅对 `格式异常 / 其他` 两类生效（`字段缺失` 走已有的单行占位闸门 P0），
    且描述里必须出现空值类措辞（为空、空值、斜杠、未填、空白、占位…）。
    错别字、逻辑矛盾等不进这条闸门。
    """
    if not isinstance(item, dict):
        return False
    type_name: str = str(item.get("type", "") or "").strip()
    if type_name not in _NA_BLOCK_ITEM_TYPES:
        return False
    text: str = f"{item.get('field', '') or ''}{item.get('summary', '') or ''}"
    return any(hint in text for hint in _NA_BLOCK_VALUE_HINTS)


def _na_block_hit(item: Dict[str, Any], report_text: str) -> Tuple[str, int]:
    """在条目所在页内定位「整块取值均为占位符」的表格块，返回 (块首行, 行数)"""
    hints: List[str] = list(_NA_BLOCK_LABEL_HINTS)
    for label in _slot_labels(item):
        for key in label_row_keys(label):
            if key not in hints:
                hints.append(key)
    page_texts: List[str] = [
        text for text in (_page_only_text(report_text, page) for page in _collect_page_refs([item]))
        if text.strip()
    ]
    for page_text in page_texts or [report_text]:
        block_line, rows = find_na_block(page_text, hints, _NA_BLOCK_MAX_ROWS)
        if block_line:
            return block_line, rows
    return "", 0


# 抽取质量信号 → 中文说明（用于降级摘要里的复核依据）
_QUALITY_FLAG_TEXT: Dict[str, str] = {
    "empty_page": "该页文字层几乎为空",
    "unverified_slot": "该页存在括号内文字未能从文本层取出（多通道+页图均未核实）",
    "single_char_lines": "该页存在大量单字成行（断行/错位）",
    "numeric_unit_break": "该页数字与单位被断行",
    "bracket_imbalance": "该页括号左右不配平",
    "alt_channel_richer": "该页第二通道文本明显更完整（主通道漏字）",
    "text_order_suspect": "该页标签与取值在文本层被拆开（PDF 文本顺序错乱）",
    "table_columns": "该页为多列表格页（文本层按视觉行拼接，单元格文字会被拆到相邻行/列）",
}

# 「文字/排版错位」类结论：在多列表格页上多为文本层按视觉行拼接造成的抽取伪影
_LAYOUT_OFFSET_KEYWORDS: Tuple[str, ...] = (
    "错位",
    "排版",
    "拆分",
    "拼接",
    "位置错乱",
    "文字位置",
    "对齐异常",
    "列标题",
)
_TABLE_LAYOUT_FLAG = "table_columns"
# 表格页上同样易被「行拼接」带偏的编号类结论（序号被相邻行数字拼成 1199 之类）
_TABLE_LAYOUT_EXTRA_TYPES: Tuple[str, ...] = ("编号不一致", "章节序号异常")
# 模型越界判定「页码/重复页」的措辞：该类判定由系统页码规则统一负责
_PAGE_RULE_KEYWORDS: Tuple[str, ...] = ("疑似重复页", "正文完全一致", "内容重复")
# 页脚/页眉「空格数」类结论：pypdf 按坐标对齐补空格，字距差 0.1pt 就会多/少一个空格（实测第119/120页
# 页脚间隙 4.38pt 未补空格、第188/189页 4.5pt 补了空格），编辑无法据此判定，统一降级待确认
_SPACE_FORMAT_KEYWORDS: Tuple[str, ...] = (
    "缺少空格",
    "缺失空格",
    "缺空格",
    "空格缺失",
    "空格异常",
    "多空格",
    "空格不一致",
)
_SPACE_FORMAT_TYPES: Tuple[str, ...] = ("页码异常", "页眉页脚异常", "格式异常", "其他")
# 条目里提到的页号（支持「第13页」「第13-23页」「第13至23页」）
_PAGE_REF_TEXT_RE = re.compile(r"第\s*(\d{1,4})\s*(?:[-~—至]\s*(\d{1,4}))?\s*页")
# 表格页占条目引用页的比例达到该值才降级（含个别非表格页时不降级，避免放过真实排版问题）
_TABLE_LAYOUT_DOWNGRADE_RATIO = 0.6


def _table_layout_pages(quality: Any) -> set:
    """取出被标记「多列表格页」的页集合（优先读 table_pages，兜底读逐页 flags）"""
    pages: set = set()
    if not isinstance(quality, dict):
        return pages
    raw_pages = quality.get("table_pages")
    if isinstance(raw_pages, list):
        for entry in raw_pages:
            try:
                pages.add(int(entry))
            except (TypeError, ValueError):
                continue
    if pages:
        return pages
    raw_meta = quality.get("pages")
    if isinstance(raw_meta, list):
        for entry in raw_meta:
            if not isinstance(entry, dict):
                continue
            flags = entry.get("flags")
            if not isinstance(flags, list) or _TABLE_LAYOUT_FLAG not in flags:
                continue
            try:
                pages.add(int(entry.get("page", 0) or 0))
            except (TypeError, ValueError):
                continue
    return pages


def _item_page_refs(item: Dict[str, Any]) -> List[int]:
    """收集条目提到的页号（page/pages 字段 + summary 中的页号与页范围）"""
    refs: List[int] = []
    text = str(item.get("summary", "") or "")
    direct = f"{item.get('page', '')} {item.get('pages', '')}".strip()
    candidate_text = f"{text} {direct}"
    for matched in _PAGE_REF_TEXT_RE.finditer(candidate_text):
        try:
            start = int(matched.group(1))
        except (TypeError, ValueError):
            continue
        end_text = matched.group(2)
        end = start
        if end_text:
            try:
                end = int(end_text)
            except (TypeError, ValueError):
                end = start
        if end < start:
            start, end = end, start
        for value in range(start, min(end, start + 500) + 1):
            if value not in refs:
                refs.append(value)
    return refs


def _is_layout_offset_item(item: Dict[str, Any]) -> bool:
    """条目是否为「文字/排版错位」类结论（含表格页上易被行拼接带偏的编号/序号类）"""
    text = f"{item.get('field', '')}{item.get('type', '')}{item.get('summary', '')}"
    if any(keyword in text for keyword in _LAYOUT_OFFSET_KEYWORDS):
        return True
    item_type = str(item.get("type", "") or "")
    if any(kind in item_type for kind in _TABLE_LAYOUT_EXTRA_TYPES):
        return True
    # 页脚/页眉「空格数」类：文本层空格由坐标对齐生成，字距微小差异即多/少一个空格
    if any(keyword in text for keyword in _SPACE_FORMAT_KEYWORDS):
        return any(kind in item_type for kind in _SPACE_FORMAT_TYPES)
    return False


def _adjudicate_sequence_gap_items(
    items: List[Dict[str, Any]], quality: Any, report_text: str = ""
) -> List[Dict[str, Any]]:
    """数字类断言统一守卫（薄封装，保留原入口名，实现见 `_number_claim_guard`）

    原先跳号/缺号/位数写错三类各写一套判定，每出现一种新变体就要再加分支；
    现收敛为「断言提取 → 原文证据复核 → 只放行可证实的结论」。
    """
    return guard_number_claims(items, quality, report_text)


# 文本层兜底：列边界的坐标识别依赖「列间隙阈值」，无框线表格、合并单元格、大字号表格会被漏判
# （实测表4-1 第7页未进 table_pages，导致「备注列与有效期拼接」类结论无法降级），
# 这里按「一行被 2+ 空格/制表符切成 ≥3 段」的文本形态再兜一层
_TABULAR_CELL_GAP_RE = re.compile(r"[ \t\u3000\xa0]{2,}")
_PAGE_MARKER_SPLIT_RE = re.compile(r"【第\s*(\d+)\s*页】")


def _page_only_text(report_text: str, page: int) -> str:
    """取出指定页的正文（无页标记时返回空字符串）"""
    if not report_text:
        return ""
    parts: List[str] = _PAGE_MARKER_SPLIT_RE.split(report_text)
    for index in range(1, len(parts) - 1, 2):
        try:
            page_no: int = int(parts[index])
        except (TypeError, ValueError):
            continue
        if page_no == page:
            return parts[index + 1]
    return ""


def _page_text_looks_tabular(report_text: str, page: int) -> bool:
    """该页文本层是否呈多列形态（多行被大间隙切出 ≥3 段）"""
    text: str = _page_only_text(report_text, page)
    if not text:
        return False
    lines: List[str] = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 3:
        return False
    tabular: int = 0
    for line in lines:
        segments: List[str] = [
            segment for segment in _TABULAR_CELL_GAP_RE.split(line.strip()) if segment.strip()
        ]
        if len(segments) >= 3:
            tabular += 1
    return tabular >= 3 and tabular / len(lines) >= 0.2


# 「数据空缺」类结论：检测结果/实测值列被判「没填数值、只写判定词」
# 这类结论在表格页上常由文本层列错位造成（窄列双值、合并单元格判定列被拼到相邻行），
# 命中后回到原文按项目名回查数值：原文有值即判抽取伪影，降级待确认；原文确实无值才保留。
_DATA_GAP_KEYWORDS: Tuple[str, ...] = (
    "无实测数值",
    "无实测值",
    "未填实测值",
    "未填写实测",
    "未给出实测值",
    "无实测数据",
    "结果列为空",
    "结果列无",
    "结果栏为空",
    "结果栏无",
    "检测结果为空",
    "仅标注符合",
    "仅标注合格",
    "仅写符合",
    "只写符合",
    "仅填符合",
    "仅记录符合",
)
# 项目名候选：条目摘要里的括注，如「序号2（屈服强度）」
_PROJECT_BRACKET_RE = re.compile(r"[（(]([\u4e00-\u9fa5]{2,12})[）)]")
_PROJECT_LABEL_RE = re.compile(r"检测项目[为是：:]\s*([\u4e00-\u9fa5]{2,12})")
# 序号：如「序号2」「第2行」
_SEQ_TEXT_RE = re.compile(r"序号\s*(\d{1,3})")
_PROJECT_STOPWORDS: Tuple[str, ...] = ("符合", "合格", "不合格", "不符合", "实测值", "无实测", "空值")
# 单页回查窗口（行）：项目名所在行上下各 2 行
_RECALL_WINDOW_LINES: int = 2


def _item_project_name(item: Dict[str, Any]) -> str:
    """从条目摘要里提取检测项目名（用于按行锚定回查数值）"""
    summary: str = str(item.get("summary", "") or "")
    if not summary:
        return ""
    for matched in _PROJECT_BRACKET_RE.finditer(summary):
        candidate: str = matched.group(1).strip()
        if any(word in candidate for word in _PROJECT_STOPWORDS):
            continue
        return candidate
    labelled = _PROJECT_LABEL_RE.search(summary)
    if labelled:
        return labelled.group(1).strip()
    return ""


def _item_sequence_no(item: Dict[str, Any]) -> Optional[int]:
    """从条目摘要里提取表格序号（用于排除「序号」本身被当成实测值）"""
    summary: str = str(item.get("summary", "") or "")
    matched = _SEQ_TEXT_RE.search(summary)
    if not matched:
        return None
    try:
        return int(matched.group(1))
    except (TypeError, ValueError):
        return None


def _result_value_recall_items(
    items: List[Dict[str, Any]], quality: Any, report_text: str = ""
) -> List[Dict[str, Any]]:
    """「结果列无实测数值」类结论的原文数值回查（抽取伪影拦截）

    机制：文本层按视觉行拼接时，检测结果列的窄列双值（325/325）会被拆到相邻行/列，
    模型只看到「符合」，于是判「无实测数值」。这里回到原文该页，按项目名锚定行并取附近数字，
    排除技术要求列比较值（≥300、±4.5）与序号后，若仍能检出数值，即说明原文有值，
    结论降级为「待确认」并在摘要写明检出值，交人工复核；检不出则保留原判定（真缺失不放行）。
    """
    if not report_text or not items:
        return items
    resolved: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            resolved.append(item)
            continue
        if _normalize_match(item.get("match")) != "不通过":
            resolved.append(item)
            continue
        text_all: str = f"{item.get('field', '')}{item.get('type', '')}{item.get('summary', '')}"
        if not any(keyword in text_all for keyword in _DATA_GAP_KEYWORDS):
            resolved.append(item)
            continue
        project: str = _item_project_name(item)
        if not project:
            resolved.append(item)
            continue
        refs: List[int] = _item_page_refs(item)
        if not refs:
            resolved.append(item)
            continue
        seq: Optional[int] = _item_sequence_no(item)
        evidence: str = ""
        for page in refs:
            page_text: str = page_text_of(report_text, page)
            if not page_text:
                continue
            values: List[str] = []
            for number in row_numbers_in_text(page_text, project, window=_RECALL_WINDOW_LINES):
                text_number: str = number.strip()
                if not text_number:
                    continue
                # 排除单字符数字（行号/序号）与条目自述的序号本身
                if re.fullmatch(r"\d", text_number):
                    continue
                if seq is not None and text_number == str(seq):
                    continue
                values.append(text_number)
            if values:
                joined: str = "/".join(values[:4])
                evidence = f"第{page}页「{project}」该行原文含数值 {joined}"
                break
        if not evidence:
            resolved.append(item)
            continue
        summary: str = str(item.get("summary", "") or "").strip()
        logger.info(
            "格式审核：条目「%s」判「结果列无数值」，但原文回查到实测值（%s），降级待确认",
            str(item.get("field", "") or ""),
            evidence,
        )
        resolved.append(
            {
                **item,
                "match": "待确认",
                "summary": (
                    f"{summary}（{evidence}，疑为 PDF 文本层按视觉行拼接导致结果列错位，"
                    "请人工复核实测值）"
                ),
            }
        )
    return resolved


def _downgrade_table_layout_items(
    items: List[Dict[str, Any]], quality: Any, report_text: str = "", drop: bool = False
) -> List[Dict[str, Any]]:
    """多列表格页上的「错位类」结论降级为待确认（drop=True 时直接剔除）

    PDF 表格的文字层由独立文本块组成，按视觉行拼接后同一行会混入多个单元格片段
    （例：检查位置列的「层」与缺陷描述列的「=0.12mm)」被压到同一行、"典型照片"与"（d指…）"
    被拼成"典型照片度"），模型据此判「排版错位」实为抽取伪影。
    默认降级为待确认并保留原描述；drop=True 时按审核口径直接剔除，不再产出该条。
    引用页不全为表格页时保持原判定（宁可人工看，不放过真实排版问题）。
    坐标识别漏判的页（无框线/合并单元格表格）再用文本层多列形态兜底，避免整类结论无法降级。
    """
    table_pages = _table_layout_pages(quality)
    resolved: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            resolved.append(item)
            continue
        # 经文本覆盖率核实为「真实缺号」的条目，不再降级为待确认
        if item.get(_SEQUENCE_VERIFIED_KEY):
            resolved.append(item)
            continue
        if _normalize_match(item.get("match")) != "不通过" or not _is_layout_offset_item(item):
            resolved.append(item)
            continue
        refs = _item_page_refs(item)
        if not refs:
            resolved.append(item)
            continue
        hits: List[int] = [page for page in refs if page in table_pages]
        source: str = "坐标识别"
        if len(hits) / len(refs) < _TABLE_LAYOUT_DOWNGRADE_RATIO:
            fallback: List[int] = [
                page
                for page in refs
                if page not in table_pages and _page_text_looks_tabular(report_text, page)
            ]
            if not fallback or len(fallback) / len(refs) < _TABLE_LAYOUT_DOWNGRADE_RATIO:
                resolved.append(item)
                continue
            hits = fallback
            source = "文本层多列形态兜底"
        summary = str(item.get("summary", "") or "").strip()
        if drop:
            logger.info(
                "格式审核：条目「%s」涉及页 %s 为多列表格页（%s），错位类结论按口径直接剔除",
                str(item.get("field", "") or ""),
                f"{hits[:5]}{'...' if len(hits) > 5 else ''}",
                source,
            )
            continue
        logger.info(
            "格式审核：条目「%s」涉及页 %s 为多列表格页（%s），错位类结论降级待确认",
            str(item.get("field", "") or ""),
            f"{hits[:5]}{'...' if len(hits) > 5 else ''}",
            source,
        )
        resolved.append(
            {
                **item,
                "match": "待确认",
                "summary": (
                    f"{summary}（该页为多列表格页，PDF 文本层按视觉行拼接，"
                    "表格单元格内文字会被拆到相邻行/列，疑为抽取伪影，需人工复核）"
                ),
            }
        )
    return resolved


# 条目自身已表明「无需处置 / 属抽取伪影」时，不应再作为不通过项输出
_SELF_DISMISSED_KEYWORDS: Tuple[str, ...] = (
    "无需处置",
    "无需处理",
    "符合规则",
    "抽取伪影",
    "属正常",
    "无实际问题",
    "非内容异常",
    "非内容问题",
    "无异常",
    # 模型自述「不该判定」的各种说法：既已自我否定，就不该以任何结论形式占位
    "不判定",
    "不予判定",
    "不做判定",
    "不属于异常",
    "不构成异常",
    "属抽取错位",
    "抽取残缺而非内容漏填",
    "疑为抽取残缺",
)

# 「自述检查通过」的肯定语义：条目若整段只是在汇报检查过程，不构成缺陷项
_SELF_DISMISSED_AFFIRM_RE = re.compile(
    r"(与其他页一致|与全文一致|与其余页一致|与其余页面一致|均一致|全部一致|完全一致"
    r"|无格式错误|无格式问题|格式正确|无错误|无差异|无异常|未见异常|未发现问题|不存在错误)"
)
# 真正的缺陷表述：出现即说明摘要确实在描述问题，不得按「自述无问题」丢弃
_SELF_DISMISSED_NEGATIVE_WORDS: Tuple[str, ...] = (
    "不一致",
    "应为",
    "应改为",
    "误写",
    "为空",
    "缺失",
    "未填写",
    "未标注",
    "不符合",
    "遗漏",
    "缺少",
    "不符",
    "错误地",
    "矛盾",
)


def _is_self_dismissed_summary(summary: str) -> bool:
    """判断条目是否「模型已自述无问题，却仍给出不通过/待确认结论」

    两条路径：
    1. 命中既定「无需处置 / 抽取伪影 / 不判定」等自述词；
    2. 摘要整体是肯定结论（与其他页一致、无格式错误…）且**不含任何缺陷表述**，
       即整条只是在汇报「我检查了什么、结果没问题」，不应作为缺陷项占位。

    第 2 条用于覆盖关键词表补不完的变体写法，例如：
    「第239页页眉报告编号为 X，与其他页一致，但页脚页码为 235，无格式错误」。
    """
    text = str(summary or "").strip()
    if not text:
        return False
    if any(keyword in text for keyword in _SELF_DISMISSED_KEYWORDS):
        return True
    if not _SELF_DISMISSED_AFFIRM_RE.search(text):
        return False
    return not any(word in text for word in _SELF_DISMISSED_NEGATIVE_WORDS)


# 单元格原文为占位符（表示「该栏不适用」）时，不得判字段缺失
_ABSENCE_HINTS: Tuple[str, ...] = ("为空", "空白", "未填写", "未填", "为空值", "缺失")
_PLACEHOLDER_CELL_RE = re.compile(
    r"(?:^|[\s|｜，,、])[/／—–\-](?=[\s|｜，,、]|$)"
    r"|(?:^|[\s|｜，,、])(?:无|不适用|N/A|n/a)(?=[\s|｜，,、]|$)"
)
_ROW_ID_RES: Tuple[re.Pattern[str], ...] = (
    re.compile(r"表\s*(\d+(?:\s*-\s*\d+)?)"),
    re.compile(r"序号\s*(\d+)"),
    re.compile(r"第\s*(\d+)\s*行"),
    re.compile(r"[\u4e00-\u9fa5]{2,4}(?=[、，,和与])"),
)


def _extract_row_ids(text: str) -> List[str]:
    """从条目描述中提取可定位到表格行的标识（表号 / 序号 / 行号 / 姓名）"""
    ids: List[str] = []
    for pattern in _ROW_ID_RES:
        for match in pattern.finditer(text or ""):
            token = match.group(0).strip()
            if token and token not in ids:
                ids.append(token)
            # 「序号3」「第2行」同时产出纯数字，便于按行首序号匹配表格行
            digits = match.group(1) if match.groups() else ""
            if digits and digits not in ids:
                ids.append(digits)
    return ids


def _row_matches(text: str, row_ids: List[str]) -> bool:
    """判断某行是否命中条目定位（纯数字按行首序号匹配，避免误命中页码/数量）"""
    for token in row_ids:
        if token.isdigit():
            if re.match(rf"^{token}(?!\d)", text):
                return True
        elif token in text:
            return True
    return False


def _placeholder_scope_text(report_text: str, summary: str) -> str:
    """把检索范围收敛到该表附近，避免「序号N」误命中其它表格的行"""
    table_ids = [token for token in _extract_row_ids(summary) if token.startswith("表")]
    for table_id in table_ids:
        start = report_text.find(table_id)
        if start < 0:
            start = report_text.find(table_id.replace(" ", ""))
        if start >= 0:
            tail = report_text[start:]
            # 只在本表范围内检索：遇到下一个表号即截止，避免命中其它表的同名序号行
            others = [
                match.start()
                for match in re.finditer(r"表\s*\d+(?:\s*-\s*\d+)?", tail)
                if match.start() > 0
            ]
            window = tail[: others[0]] if others else tail
            return "\n".join(window.splitlines()[:120])
    return report_text


def _find_placeholder_row(report_text: str, row_ids: List[str]) -> str:
    """在报告文本中定位该行，返回含独立占位符的行文本（找不到返回空串）"""
    for line in report_text.splitlines():
        text = line.strip()
        if not text or len(text) > 200:
            continue
        if not _row_matches(text, row_ids):
            continue
        if _PLACEHOLDER_CELL_RE.search(text):
            return text
    return ""


def _drop_placeholder_absence_items(
    items: List[Dict[str, Any]],
    report_text: str = "",
) -> List[Dict[str, Any]]:
    """丢弃「单元格原文是占位符、却被判字段缺失」的条目

    表格中 / 、／、—、–、-、无、不适用、N/A 表示「该栏不适用」（如组次列每行填 / 表示无第二组），
    按业务口径不属于字段缺失。模型有时把占位符读成「空白」，这里按原文回查：
    能在报告文本中定位到该行、且该行出现独立占位符 → 丢弃；定位不到则不拦截（宁放过不误杀）。
    """
    if not report_text:
        return items
    kept: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        if str(item.get("type", "") or "").strip() != "字段缺失":
            kept.append(item)
            continue
        summary = str(item.get("summary", "") or "")
        if not any(hint in summary for hint in _ABSENCE_HINTS):
            kept.append(item)
            continue
        row_ids = _extract_row_ids(summary)
        if not row_ids:
            kept.append(item)
            continue
        row_text = _find_placeholder_row(_placeholder_scope_text(report_text, summary), row_ids)
        if not row_text:
            kept.append(item)
            continue
        logger.info(
            "格式审核：字段缺失条目「%s」定位行原文为占位符，按「不适用」丢弃：%s",
            str(item.get("field", "") or summary[:40]),
            row_text[:80],
        )
    return kept


def _drop_self_dismissed_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """丢弃「模型自述无需处置、却仍标不通过」的自相矛盾条目

    分片扫描与格式审核的提示词都明确「抽取伪影不判不通过」，但模型有时会把
    「…属表格抽取伪影，符合规则无需处置」写进 summary 的同时仍标 match=不通过，
    这类条目会让报告出现无意义的不通过项，按审核口径直接丢弃。
    """
    kept: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        summary = str(item.get("summary", "") or "")
        if _normalize_match(item.get("match")) not in ("不通过", "待确认"):
            kept.append(item)
            continue
        if not _is_self_dismissed_summary(summary):
            kept.append(item)
            continue
        logger.info("格式审核：条目自述无需处置，丢弃：%s", summary[:80])
    return kept


# 模型越界判定的「重复页 / 正文完全一致」条目：页码与重复页由系统规则统一判定
def _drop_page_rule_items(items: List[Dict[str, Any]], quality: Any) -> List[Dict[str, Any]]:
    """丢弃表格页上由模型越界判定的「重复页 / 正文完全一致」条目

    照片页与仅有表头的表格页文字层高度相似，分片扫描会判成「正文完全一致，疑似重复页」；
    按提示词口径，跳号/重号/缺页/空白页/重复页一律由系统页码规则判定，模型不得输出。
    仅当条目引用页中表格页占比达标时才丢弃，避免误删普通正文页上的真实内容不连续。
    """
    table_pages = _table_layout_pages(quality)
    if not table_pages:
        return items
    kept: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        summary = str(item.get("summary", "") or "")
        if _normalize_match(item.get("match")) != "不通过" or not any(
            keyword in summary for keyword in _PAGE_RULE_KEYWORDS
        ):
            kept.append(item)
            continue
        refs = _item_page_refs(item)
        if not refs:
            kept.append(item)
            continue
        hits = [page for page in refs if page in table_pages]
        if len(hits) / len(refs) < _TABLE_LAYOUT_DOWNGRADE_RATIO:
            kept.append(item)
            continue
        logger.info("格式审核：条目属页码规则越界判定（重复页/正文一致），丢弃：%s", summary[:80])
    return kept


def _suspect_page_flags(quality: Any) -> Dict[int, List[str]]:
    """从抽取质量报告中取出「可疑页 → 信号列表」映射"""
    mapping: Dict[int, List[str]] = {}
    if not isinstance(quality, dict):
        return mapping
    raw_pages = quality.get("pages")
    if not isinstance(raw_pages, list):
        return mapping
    for entry in raw_pages:
        if not isinstance(entry, dict):
            continue
        flags = entry.get("flags")
        if not isinstance(flags, list) or not flags:
            continue
        try:
            page_no = int(entry.get("page", 0) or 0)
        except (TypeError, ValueError):
            continue
        mapping[page_no] = [str(flag) for flag in flags]
    return mapping


def _extraction_residual_reason(item: Dict[str, Any], suspect: Dict[int, List[str]]) -> str:
    """若条目所在页存在抽取残缺信号，返回复核依据说明（否则返回空串）

    只有「结构性残缺信号」（空页/断行/单字成行/括号不配平/第二通道更完整）才算依据，
    空槽本身不作为依据，避免真漏填被自身的空槽无限降级。
    """
    if not suspect:
        return ""
    pages = _collect_page_refs([item])
    hit_flags: List[str] = []
    hit_pages: List[int] = []
    for page_no in pages:
        flags = suspect.get(page_no)
        if not flags:
            continue
        hit_pages.append(page_no)
        for flag in flags:
            text = _QUALITY_FLAG_TEXT.get(flag, "")
            if text and text not in hit_flags:
                hit_flags.append(text)
    if not hit_pages:
        return ""
    return f"第{'、'.join(str(p) for p in hit_pages)}页抽取质量偏低（{'；'.join(hit_flags)}）"


# 「标签：值」取值的噪声前缀（避免把标点/分隔符当值）
_LABEL_VALUE_NOISE_RE = re.compile(r"^[\s　]*[，。；、|｜:：]")


def _label_value_elsewhere(report_text: str, labels: List[str]) -> Tuple[str, str]:
    """在全文里查找「标签：值」形态的取值，返回 (命中的标签, 取值)

    只认同一行内、冒号后紧跟的取值（2-60 字）；跨行/跨列的情形由表格结构化字段表兜底。
    用途：判断「本处值为空」究竟是内容真的漏填，还是 PDF 文本顺序错乱导致标签与值被拆开。
    """
    if not isinstance(report_text, str) or not report_text.strip():
        return "", ""
    for label in labels:
        cleaned: str = str(label or "").strip()
        if len(cleaned) < 2:
            continue
        pattern = re.compile(re.escape(cleaned) + r"[ \t　]*[:：][ \t　]*([^\n：:|｜]{2,60})")
        for matched in pattern.finditer(report_text):
            value: str = re.sub(r"\s+", " ", matched.group(1)).strip(" 　，。；、|｜")
            if len(value) < 2 or _LABEL_VALUE_NOISE_RE.match(value):
                continue
            if not re.search(r"[\u4e00-\u9fa5A-Za-z0-9]", value):
                continue
            return cleaned, value
    return "", ""


def _order_suspect_pages(quality: Any) -> set:
    """取出被标记「文本顺序错乱」的页集合（同页既有孤标签行又有孤立值行）"""
    pages: set = set()
    if not isinstance(quality, dict):
        return pages
    raw = quality.get("text_order_pages")
    if isinstance(raw, list):
        for entry in raw:
            try:
                pages.add(int(entry))
            except (TypeError, ValueError):
                continue
    return pages


def _candidate_field_state(labels: List[str], candidates: Any, report_text: str) -> str:
    """按字段候选表做三态判定（P3）：

    mapped_missing —— 候选表里该字段有值而报告此处为空：抽取/映射缺陷，不能判「报告缺项」
    unreadable     —— 原文有该字段标签但取不到值：版式/OCR 导致读不到，判「待确认」
    返回空串表示候选表未覆盖该标签，沿用原有判定
    """
    if not isinstance(candidates, dict) or not candidates:
        return ""
    for label in labels:
        field: str = match_target_field(label)
        if not field:
            continue
        state: str = field_state(field, candidates, None, report_text)
        if state in ("mapped_missing", "unreadable"):
            return state
    # 候选表里该字段取到的是占位符（/ — 无）→ 表示该项不适用，不能判「字段缺失」
    fields_raw: Any = candidates.get("fields")
    if isinstance(fields_raw, dict):
        for label in labels:
            field = match_target_field(label)
            if not field:
                continue
            entries: Any = fields_raw.get(field)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if isinstance(entry, dict) and is_placeholder_value(entry.get("value")):
                    return "placeholder"
    return ""


# 同页字段缺失条目达到该数量，且该页被标记「文本顺序错乱」→ 判定整页抽取不可靠
_PAGE_WIDE_MISSING_MIN_ITEMS = 3


def _suppress_page_wide_extraction_missing(
    items: List[Dict[str, Any]], quality: Any
) -> List[Dict[str, Any]]:
    """整页抽取不可靠时，抑制该页全部「字段缺失」类条目

    委托书/记录表这类页面一旦「标签与取值在文本层被拆开」，该页所有栏位都会被抽成空值，
    于是逐字段产出 N 条「字段缺失」。这类条目同源同因、且都属于「抽取残缺而非内容漏填」，
    逐条降级成待确认只会淹没真实问题，因此整页抑制并汇总记一条日志。

    仅当该页被标记「文本顺序错乱」且字段缺失条目数 ≥ `_PAGE_WIDE_MISSING_MIN_ITEMS` 时才抑制，
    避免把个别真实漏填一并抹掉。
    """
    if not items or not isinstance(quality, dict):
        return items
    order_pages = _order_suspect_pages(quality)
    if not order_pages:
        return items

    counts: Dict[int, int] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        type_name = str(item.get("type", "") or "").strip()
        field_name = str(item.get("field", "") or "").strip()
        if type_name not in _LAYOUT_CHECK_TYPES and field_name != _EMPTY_SLOT_FIELD:
            continue
        for page in _collect_page_refs([item]):
            if page in order_pages:
                counts[page] = counts.get(page, 0) + 1

    blocked = {page for page, count in counts.items() if count >= _PAGE_WIDE_MISSING_MIN_ITEMS}
    if not blocked:
        return items

    kept: List[Dict[str, Any]] = []
    suppressed: Dict[int, int] = {}
    for item in items:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        type_name = str(item.get("type", "") or "").strip()
        field_name = str(item.get("field", "") or "").strip()
        if type_name not in _LAYOUT_CHECK_TYPES and field_name != _EMPTY_SLOT_FIELD:
            kept.append(item)
            continue
        hit_pages = [page for page in _collect_page_refs([item]) if page in blocked]
        if not hit_pages:
            kept.append(item)
            continue
        suppressed[hit_pages[0]] = suppressed.get(hit_pages[0], 0) + 1

    for page, count in sorted(suppressed.items()):
        logger.info(
            "格式审核：第%d页文本顺序错乱且存在 %d 个字段缺失条目，判定为整页抽取不可靠，已整体抑制（抽取残缺而非内容漏填）",
            page,
            count,
        )
    return kept


def _resolve_layout_missing(
    items: List[Dict[str, Any]],
    table_fields: Dict[str, Any],
    quality: Any = None,
    report_text: str = "",
    candidates: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    """真缺失 / 假缺失分流：内容其实存在（全文别处有值）时不得判「字段缺失」

    依据（按优先级）：
    1. 该标签在全文另一处已取到值，且本页被标记「文本顺序错乱」→ 纯抽取问题，**抑制该条**；
    2. 该标签在全文另一处已取到值 → 降级待确认，写明另一处取值，供人工判断是否为续表表头/签署栏；
    3. 表格结构化字段表里有值 → 降级待确认；
    4. 条目所在页有其他结构性残缺信号（空页/断行/单字成行/括号不配平/第二通道更完整）→ 降级待确认。
    """
    suspect = _suspect_page_flags(quality)
    order_pages = _order_suspect_pages(quality)
    table_ready: bool = isinstance(table_fields, dict) and bool(table_fields)
    resolved: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            resolved.append(item)
            continue
        type_name = str(item.get("type", "") or "").strip()
        field_name = str(item.get("field", "") or "").strip()
        # P0-0：「整块占位」闸门（独立于 type 归属）
        # 表格多行取值全为 / — 无 时表示该栏不适用（如职业资格表整表无参与人员），
        # 既不是字段缺失，也不是格式异常。与「单行占位」闸门互补，先于类型过滤执行。
        if _is_na_block_candidate(item):
            block_line, block_rows = _na_block_hit(item, report_text)
            if block_line:
                logger.info(
                    "格式审核：条目「%s」指向的表格块（自「%s」起连续 %d 行）取值均为占位符"
                    "（表示该栏不适用），不判格式异常/字段缺失，已剔除",
                    field_name or block_line,
                    block_line,
                    block_rows,
                )
                continue
        if type_name not in _LAYOUT_CHECK_TYPES and field_name != _EMPTY_SLOT_FIELD:
            resolved.append(item)
            continue
        summary = str(item.get("summary", "") or "").strip()
        labels: List[str] = _slot_labels(item)
        slot_labels: List[str] = []
        for label in labels:
            for variant in _label_variants(label):
                if variant not in slot_labels:
                    slot_labels.append(variant)
        if not slot_labels:
            slot_labels = labels
        # P0：取值为占位符（/ — 无 等）表示该项不适用，报告并未漏填 → 第一条闸门就剔除
        placeholder_key, placeholder_tokens = _placeholder_only_row(report_text, slot_labels)
        if placeholder_key:
            logger.info(
                "格式审核：条目「%s」在原文「%s」行的取值仅为占位符“%s”（表示该项不适用），不判字段缺失，已剔除",
                field_name or placeholder_key,
                placeholder_key,
                placeholder_tokens,
            )
            continue
        other_label, other_value = _label_value_elsewhere(report_text, slot_labels)
        order_hit: bool = any(page in order_pages for page in _collect_page_refs([item]))
        if other_value and order_hit:
            logger.info(
                "格式审核：「%s」在全文另一处已取到值“%s”，且该页文本顺序错乱，抑制该字段缺失条目",
                other_label or field_name,
                other_value,
            )
            continue
        if other_value:
            resolved.append(
                {
                    **item,
                    "match": "待确认",
                    "summary": (
                        f"{summary}；全文另一处已取到「{other_label}」=“{other_value}”，"
                        "本处为空，需人工确认是否为续表表头/签署栏等无值栏位"
                    ),
                }
            )
            continue
        hit_label: str = ""
        hit_value: str = ""
        if table_ready:
            for label in slot_labels:
                matched_label, value = match_field(table_fields, label)
                if value:
                    hit_label, hit_value = matched_label or label, value
                    break
        if hit_value and is_placeholder_value(hit_value):
            # 表格里该列取值是占位符 → 报告填了「不适用」，不是漏填
            logger.info(
                "格式审核：字段「%s」在表格中取值为占位符“%s”（表示该项不适用），不判字段缺失，已剔除",
                hit_label or field_name,
                str(hit_value).strip(),
            )
            continue
        if hit_value:
            # 表格结构化通道已经取到值 → 属抽取/版式缺陷，报告本身并不缺项，不应产出缺失条目
            logger.info(
                "格式审核：字段「%s」表格通道已取到值“%s”，抑制该字段缺失条目（抽取缺陷而非内容漏填）",
                hit_label or field_name,
                str(hit_value)[:40],
            )
            continue
        if _is_signature_slot(item):
            # 签字/签章为手写或图片，签字表整行在文本层会被拆散：机器读不到 ≠ 报告没填。
            # 该类条目连「待确认」都不保留，避免长期占据人工复核清单。
            logger.info(
                "格式审核：条目「%s」指向签字/签章/签署栏位，文本层无法判定是否已填/已签，直接剔除",
                field_name,
            )
            continue
        residual = _extraction_residual_reason(item, suspect)
        if residual:
            resolved.append(
                {
                    **item,
                    "match": "待确认",
                    "summary": f"{summary}；但{residual}，疑为抽取残缺而非内容漏填，需人工复核",
                }
            )
            continue
        state_code: str = _candidate_field_state(slot_labels, candidates, report_text)
        if state_code == "mapped_missing":
            # 候选表已解析到该字段有值 → 属抽取/映射缺陷，同样不产出缺失条目
            logger.info(
                "格式审核：字段「%s」候选表已解析到有值，抑制该字段缺失条目（映射缺陷而非报告漏填）",
                field_name,
            )
            continue
        if state_code == "placeholder":
            # 候选表取到的是占位符 → 该项不适用，报告并未漏填
            logger.info(
                "格式审核：字段「%s」候选表取值为占位符（表示该项不适用），不判字段缺失，已剔除",
                field_name,
            )
            continue
        if state_code == "unreadable":
            resolved.append(
                {
                    **item,
                    "match": "待确认",
                    "summary": f"{summary}；原文存在该字段标签但无可读值（版式/OCR 影响），需人工确认是否真为空",
                }
            )
            continue
        resolved.append(item)
    return resolved


def _status_with_pending(raw_status: Any, items: List[Dict[str, Any]]) -> str:
    """按条目 match 汇总状态：有「不通过」→不通过；仅剩「待确认」条目→待确认；无条目再回落模型状态"""
    fail_count = sum(1 for item in items if _normalize_match(item.get("match")) == "不通过")
    if fail_count > 0:
        return "不通过"
    if items:
        return "待确认"
    # 条目被全部剔除后不可能维持「不通过」（否则出现不通过却 0 条的矛盾）
    if _normalize_match(raw_status) == "不通过":
        return "通过"
    return _normalize_status(raw_status, 0)


def _sub_issue_supported(sub: str, report_text: str) -> bool:
    """单个语言类子项是否具备可核对的依据

    三类依据不成立：
    1. 引用文本呈「抽取串行失真」特征（PDF 换行/表格重排导致，不是作者写错）；
    2. 给了「应为 X」但 X 的量化信息在原文中找不到（模型自行推断）；
    3. 既没给「应该改成什么」，也没说「缺什么要素」。
    """
    if not isinstance(sub, str) or not sub.strip():
        return False
    if _detect_extraction_noise(sub):
        return False
    target = _extract_rewrite_target(sub)
    if target and not _is_rewrite_traceable(target, report_text):
        return False
    return _has_rewrite_hint(sub) or _has_missing_hint(sub)


def _rebuild_sub_issue_summary(valid_subs: List[str]) -> str:
    """按剩余有效子项重建摘要（保留「共 N 处：1) …」的既有写法）"""
    if len(valid_subs) == 1:
        return valid_subs[0]
    listed = "；".join(f"{index}) {sub}" for index, sub in enumerate(valid_subs, 1))
    return f"共 {len(valid_subs)} 处：{listed}"


def _drop_unverifiable_language_items(
    items: List[Dict[str, Any]],
    report_text: str = "",
) -> List[Dict[str, Any]]:
    """语言类结论（错别字 / 语句不通）在产出前逐处核验依据，剔除不可核实的部分

    - 错别字：两侧文本归一后完全相同 → 差异不存在，整条剔除；
    - 语句不通：逐处核验，剔除「抽取串行失真 / 改写建议原文无依据 / 未给依据」的子项，
      全部子项都不成立时整条剔除，避免同类假阳性反复出现在结论里。
    """
    kept: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        field_name = str(item.get("field", "") or "").strip()
        summary = str(item.get("summary", "") or "").strip()
        type_name = str(item.get("type", "") or "").strip()
        if type_name == "错别字" and _has_empty_diff(summary):
            logger.info(
                "格式审核：错别字条目「%s」两侧文本归一后完全相同，差异不存在，剔除",
                field_name,
            )
            continue
        if type_name in _SEMANTIC_TYPES:
            sub_issues = _split_sub_issues(summary)
            if sub_issues:
                valid_subs = [sub for sub in sub_issues if _sub_issue_supported(sub, report_text)]
                if not valid_subs:
                    logger.info(
                        "格式审核：语句类条目「%s」%d 处依据均不成立（抽取串行失真/改写无原文依据/未给依据），整条剔除",
                        field_name,
                        len(sub_issues),
                    )
                    continue
                if len(valid_subs) != len(sub_issues):
                    logger.info(
                        "格式审核：语句类条目「%s」剔除 %d 处无依据子项，保留 %d 处",
                        field_name,
                        len(sub_issues) - len(valid_subs),
                        len(valid_subs),
                    )
                    pruned = dict(item)
                    pruned["summary"] = _rebuild_sub_issue_summary(valid_subs)
                    pruned.pop("details", None)
                    pruned.pop("count", None)
                    kept.append(pruned)
                    continue
            elif not _sub_issue_supported(summary, report_text):
                logger.info(
                    "格式审核：语句类条目「%s」未给出可核对的改写建议或缺失要素，剔除",
                    field_name,
                )
                continue
        kept.append(item)
    return kept


def _qty_items(text: str, offset: int = 0) -> List[Dict[str, str]]:
    """检测“共X座，包括Y座”类总数/分项数量矛盾"""
    items: List[Dict[str, str]] = []
    for pattern in _QTY_CONTRADICTION_PATTERNS:
        for match in pattern.finditer(text):
            groups = match.groups()
            if len(groups) != 3:
                continue
            matched = match.group(0)
            if matched.find("共") < matched.find("包括"):
                total, unit, part = int(groups[0]), groups[1], int(groups[2])
            else:
                part, unit, total = int(groups[0]), groups[1], int(groups[2])
            if part <= total:
                continue
            snippet = _snippet(text, match.start(), match.end())
            items.append(
                _rule_item(
                    _page_of(text, match.start(), offset),
                    "逻辑矛盾",
                    f"“{snippet}”中前文总数为{total}{unit}，后文分项为{part}{unit}，分项数大于总数，前后矛盾",
                )
            )
    return items


def _match_page_label(text_segment: str) -> Tuple[int, int, str, str] | None:
    """匹配页脚页码标签，返回 (printed, declared_total, order, raw)"""
    page_first = _PAGE_LABEL_PAGE_FIRST_RE.search(text_segment)
    if page_first:
        return int(page_first.group(1)), int(page_first.group(2)), "page_first", page_first.group(0)
    total_first = _PAGE_LABEL_TOTAL_FIRST_RE.search(text_segment)
    if total_first:
        return int(total_first.group(2)), int(total_first.group(1)), "total_first", total_first.group(0)
    return None


# 页脚标注的宽松匹配：文本抽取换行可能把「第X页 共Y页」拆开，拆断不判异常
_SIMPLE_PAGE_NO_RE = re.compile(r"第\s*(\d{1,4})\s*页")
_SIMPLE_TOTAL_RE = re.compile(r"共\s*(\d{1,4})\s*页")


def _label_of(page_text: str) -> Tuple[Optional[int], Optional[int]]:
    """从单页文本解析页脚标注，返回 (印刷页码, 标注总页数)

    先按页首/页尾的完整标注匹配；未命中时整页宽松查找（允许两段被换行拆断），
    避免文本抽取换行导致「第X页 共Y页」拆开后误判为缺页码。
    """
    head, tail = page_text[:120], page_text[-160:]
    for candidate in (head, tail):
        label = _match_page_label(candidate)
        if label:
            return label[0], label[1]
    printed: Optional[int] = None
    total: Optional[int] = None
    page_match = _SIMPLE_PAGE_NO_RE.search(page_text)
    if page_match:
        printed = int(page_match.group(1))
    total_match = _SIMPLE_TOTAL_RE.search(page_text)
    if total_match:
        total = int(total_match.group(1))
    if printed is None and total is None:
        fraction = _PAGE_FRACTION_RE.search(tail) or _PAGE_FRACTION_RE.search(page_text)
        if fraction:
            printed = int(fraction.group(1))
            total = int(fraction.group(2))
    return printed, total


def _page_layout(text: str) -> List[Dict[str, Any]]:
    """按「【第N页】」标记切页，返回 [{"physical":物理页序,"printed":印刷页码,"total":标注总页数}]"""
    markers = list(_PAGE_MARKER_RE.finditer(text))
    layout: List[Dict[str, Any]] = []
    for idx, marker in enumerate(markers):
        start = marker.end()
        end = markers[idx + 1].start() if idx + 1 < len(markers) else len(text)
        printed, total = _label_of(text[start:end])
        layout.append(
            {
                "physical": int(marker.group(1)),
                "printed": printed,
                "total": total,
            }
        )
    return layout


def _body_offset(layout: List[Dict[str, Any]]) -> int:
    """正文起点偏移（前置页数）：物理页序与印刷页码之差的众数

    封面、声明、目录、签字表等前置页通常不标注页码或使用其他编号，
    因此「物理页序 - 印刷页码」的多数取值即为正文起始偏移，目录后第1页为正文第1页。
    """
    diffs: List[int] = []
    first_body_physical: Optional[int] = None
    for entry in layout:
        physical = int(entry.get("physical", 0) or 0)
        printed = entry.get("printed")
        if physical > 0 and isinstance(printed, int) and printed > 0:
            diffs.append(physical - printed)
            if printed == 1:
                first_body_physical = physical if first_body_physical is None else min(first_body_physical, physical)
    # 优先以「页脚标注第1页」的物理位置确定正文起点：多数页页码错标时众数会失真
    if first_body_physical is not None and first_body_physical > 1:
        return first_body_physical - 1
    if not diffs:
        return 0
    counts: Dict[int, int] = {}
    for diff in diffs:
        counts[diff] = counts.get(diff, 0) + 1
    best = max(counts.items(), key=lambda pair: (pair[1], -pair[0]))[0]
    # 负偏移说明整篇页码整体前移（属页码错误而非前置页），按 0 处理以便报出
    if best < 0 or best >= len(layout):
        return 0
    return best


def _body_page_bounds(layout: List[Dict[str, Any]]) -> Tuple[int, int, int]:
    """计算正文页界：返回（前置页数量, 正文实际总页数, 正文最后一页的物理页序）

    前置页（封面/声明/目录）不计入正文，用「物理页序 - 印刷页码」的众数推定；
    后置页（封底/签字表等无页码页）同样不计入：正文末尾取最后一个标注了页码的物理页，
    避免把尾部无页码页算进正文总页数（否则会出现 251 → 253 这类虚高）。
    """
    offset = _body_offset(layout)
    labeled = [
        int(entry.get("physical", 0) or 0)
        for entry in layout
        if isinstance(entry.get("printed"), int)
    ]
    last_body_physical = max(labeled) if labeled else len(layout)
    if last_body_physical <= offset:
        last_body_physical = len(layout)
    body_total = max(last_body_physical - offset, 1)
    return offset, body_total, last_body_physical


def _body_printed_sequence(
    layout: List[Dict[str, Any]], offset: int, last_body_physical: int
) -> List[int]:
    """取正文页范围内、按物理页序排列的印刷页码序列（缺标注的页跳过）"""
    sequence: List[int] = []
    for entry in layout:
        physical = int(entry.get("physical", 0) or 0)
        printed = entry.get("printed")
        if physical <= offset or physical > last_body_physical:
            continue
        if isinstance(printed, int) and printed > 0:
            sequence.append(printed)
    return sequence


def _sequence_defects(sequence: List[int]) -> Tuple[Dict[int, int], List[int]]:
    """检测印刷页码序列的重号与缺号：返回（{重号页码: 出现次数}, 缺号列表）

    与「逐页值比对」互补：逐页比对只能发现「某页标错」，
    真实缺页（物理页被删除/合并）时逐页比对仍对齐，只能靠序列断裂发现。
    """
    counts: Dict[int, int] = {}
    for value in sequence:
        counts[value] = counts.get(value, 0) + 1
    duplicates = {value: count for value, count in counts.items() if count > 1}
    if not counts:
        return duplicates, []
    upper = max(counts)
    missing = [number for number in range(1, upper + 1) if number not in counts]
    return duplicates, missing


def _duplicate_hint(duplicates: Dict[int, int]) -> str:
    """重号描述：如「第15页出现2次」"""
    return "、".join(
        f"第{number}页出现{count}次" for number, count in sorted(duplicates.items())
    )


def _missing_hint(missing: List[int], sequence: List[int]) -> str:
    """缺号位置描述：如「（第15页后直接为第17页）」，便于直接定位断点"""
    if not missing:
        return ""
    first = missing[0]
    before = [value for value in sequence if value < first]
    after = [value for value in sequence if value > first]
    parts: List[str] = []
    if before:
        parts.append(f"第{max(before)}页后")
    if after:
        parts.append(f"直接为第{min(after)}页")
    if not parts:
        return ""
    return f"（{''.join(parts)}）"


def _page_number_items(text: str) -> List[Dict[str, str]]:
    """核对页脚印刷页码与正文页序、标注总页数与正文实际页数

    口径与审核提示词一致：封面/声明/目录/签字表/封底不计入正文，
    正文页码 = 物理页序 - 前置页数，正文实际页数 = 物理总页数 - 前置页数。
    """
    layout = _page_layout(text)
    if not layout:
        return []
    offset, body_total, last_body_physical = _body_page_bounds(layout)
    wrong: List[Tuple[int, int]] = []
    totals: List[int] = []
    for entry in layout:
        physical = int(entry.get("physical", 0) or 0)
        if physical > last_body_physical:
            # 后置页（封底/签字表等）不参与正文页码与总页数校验
            continue
        expected = physical - offset
        printed = entry.get("printed")
        if isinstance(printed, int) and expected >= 1 and printed != expected:
            wrong.append((expected, printed))
        declared = entry.get("total")
        if isinstance(declared, int):
            totals.append(declared)
    items: List[Dict[str, str]] = []
    sequence = _body_printed_sequence(layout, offset, last_body_physical)
    duplicates, missing = _sequence_defects(sequence)
    if wrong:
        expected_pages = [pair[0] for pair in wrong]
        span = _page_span_text(expected_pages)
        # 全量列出每处标错，不省略
        detail = "；".join(
            f"正文第{e}页标为第{p}页（应为第{e}页）" for e, p in wrong
        )
        summary = f"共{len(wrong)}处，涉及正文第{span}页：{detail}"
        # 标错会连带产生重号/缺号，属同一处缺陷的不同表现：合并进同一条摘要，避免重复计数
        side_effects: List[str] = []
        if duplicates:
            side_effects.append("并造成重号（" + _duplicate_hint(duplicates) + "）")
        if missing:
            side_effects.append(f"因此正文第{_page_span_text(missing)}页缺号{_missing_hint(missing, sequence)}")
        if side_effects:
            summary = f"{summary}；{'，'.join(side_effects)}"
        items.append(_rule_item("页码", "页码异常", summary))
    elif duplicates or missing:
        # 无逐页标错但印刷页码序列本身断裂（真实缺页/重号），同样属页码异常
        parts: List[str] = []
        if duplicates:
            parts.append(f"重号：{_duplicate_hint(duplicates)}")
        if missing:
            parts.append(f"缺号：正文第{_page_span_text(missing)}页缺失{_missing_hint(missing, sequence)}")
        items.append(_rule_item("页码", "页码异常", "，".join(parts)))
    if totals:
        mismatched = [value for value in totals if value != body_total]
        if mismatched:
            counts: Dict[int, int] = {}
            for value in mismatched:
                counts[value] = counts.get(value, 0) + 1
            declared_show = max(counts.items(), key=lambda pair: (pair[1], -pair[0]))[0]
            summary = f"全文总页数写的是{declared_show}，正文实际总页数是{body_total}"
            if len(set(totals)) > 1:
                summary = f"{summary}，且全篇标注不一致"
            items.append(_rule_item("页码", "页码异常", summary))
    return items


def _page_missing_items(text: str) -> List[Dict[str, str]]:
    """页脚页码标注缺失的确定性判定（正文页缺失才报，前置/后置页不要求标注）"""
    if not text:
        return []
    layout = _page_layout(text)
    if len(layout) >= 2:
        offset, body_pages, last_body_physical = _body_page_bounds(layout)
        missing: List[int] = []
        for entry in layout:
            physical = int(entry.get("physical", 0) or 0)
            if physical <= offset or physical > last_body_physical:
                # 封面/声明/目录等前置页、封底/签字表等后置页不要求页码标注
                continue
            if entry.get("printed") is not None or entry.get("total") is not None:
                continue
            missing.append(physical - offset)
        if not missing:
            return []
        if len(missing) >= body_pages:
            return [
                _rule_item(
                    "页码",
                    "页码异常",
                    f"正文共{body_pages}页均未标注页码与总页数，无法核实页码连续性及总页数一致性",
                )
            ]
        span = _page_span_text(missing)
        return [_rule_item("页码", "页码异常", f"共{len(missing)}处，涉及正文第{span}页，页脚缺少页码标注")]
    # 无分页标记（如 DOCX 未按页切分）：仅在长文档且全文找不到任何页码标注时判定
    if len(text) < 3000:
        return []
    if (
        _PAGE_LABEL_PAGE_FIRST_RE.search(text)
        or _PAGE_LABEL_TOTAL_FIRST_RE.search(text)
        or _PAGE_FRACTION_RE.search(text)
        or _SIMPLE_PAGE_NO_RE.search(text)
        or _SIMPLE_TOTAL_RE.search(text)
    ):
        return []
    return [
        _rule_item(
            "页码",
            "页码异常",
            "全文未标注页码与总页数，无法核实页码连续性及总页数一致性",
        )
    ]


def _is_page_label_line(line: str) -> bool:
    """该行是否仅为页脚/页眉的页码标注（「第X页 共Y页」「X/Y」「- X -」）

    只认「整行几乎就是页码标注」的行：先去掉页码标注片段，再看残留字符数，
    避免把「第5页正文：……」这类正常正文行当成页脚行删掉（否则整页会被误判为空白页）。
    """
    stripped = line.strip()
    if not stripped or len(stripped) > 30:
        return False
    residual = stripped
    for pattern in (_SIMPLE_PAGE_NO_RE, _SIMPLE_TOTAL_RE, _PAGE_FRACTION_RE):
        residual = pattern.sub("", residual)
    residual = re.sub(r"[\s\-—–_/\\、，,。.:：第页共]", "", residual)
    return len(residual) <= 6


def _strip_page_label_lines(body: str) -> str:
    """去掉页脚/页眉的页码标注行（「第X页 共Y页」「X/Y」），只保留正文用于空白页判定"""
    kept: List[str] = [line for line in body.split("\n") if not _is_page_label_line(line)]
    return "\n".join(kept)


def _page_body_texts(text: str) -> List[Tuple[int, Optional[int], str]]:
    """按页标记切出（物理页序, 印刷页码, 去页码行后的页正文）"""
    markers = list(_PAGE_MARKER_RE.finditer(text))
    result: List[Tuple[int, Optional[int], str]] = []
    for index, marker in enumerate(markers):
        start = marker.end()
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        body = text[start:end]
        printed, _total = _label_of(body)
        result.append((int(marker.group(1)), printed, _strip_page_label_lines(body)))
    return result


# 空白页判定阈值：去页码行后正文可见字符数少于该值视为页面无正文
_BLANK_PAGE_MIN_CHARS = 15
# 重复页判定的正文指纹最小长度（过短的页面正文不参与比对，避免空页互撞）
_PAGE_FP_MIN_LEN = 40


def _looks_like_figure_page(body: str) -> bool:
    """含图/表/照片等版式内容的页面不判空白页（避免把插图页误判为空白）"""
    return any(hint in body for hint in ("图", "表", "照片", "示意", "曲线"))


def _blank_duplicate_page_items(text: str) -> List[Dict[str, str]]:
    """空白页 / 重复页的确定性判定（页面物理性问题，由规则统一判定）

    判定前提：该页页脚能抽出页码标注，说明该页文本层可用，
    因此「有页码但无正文」才是真空白页，避免把扫描插图页误判为空白。
    """
    if not text:
        return []
    layout = _page_layout(text)
    if len(layout) < 2:
        return []
    offset, body_total, last_body_physical = _body_page_bounds(layout)
    if body_total < 2:
        return []
    blank_pages: List[int] = []
    fingerprints: Dict[str, List[int]] = {}
    for physical, printed, body in _page_body_texts(text):
        if physical <= offset or physical > last_body_physical:
            continue
        expected = physical - offset
        visible = re.sub(r"\s+", "", body)
        if isinstance(printed, int) and len(visible) < _BLANK_PAGE_MIN_CHARS and not _looks_like_figure_page(body):
            blank_pages.append(expected)
        if len(visible) >= _PAGE_FP_MIN_LEN and not visible.startswith("续表"):
            fingerprints.setdefault(visible[:80], []).append(expected)
    items: List[Dict[str, str]] = []
    # 全篇都「空白」说明是抽取失败而非页面空白，交给抽取质量通道处理，不在此误报
    if blank_pages and len(blank_pages) < body_total:
        span = _page_span_text(blank_pages)
        items.append(
            _rule_item(
                "内容连续性",
                "内容不连续",
                f"共{len(blank_pages)}处，涉及正文第{span}页，页脚有页码标注但页面无正文内容，疑似空白页",
            )
        )
    repeated = [pages for pages in fingerprints.values() if len(pages) > 1]
    if repeated:
        flat: List[int] = []
        detail: List[str] = []
        for pages in repeated:
            flat.extend(pages)
            detail.append("第" + "、第".join(str(page) for page in sorted(pages)) + "页正文完全一致")
        span = _page_span_text(flat)
        items.append(
            _rule_item(
                "内容连续性",
                "内容不连续",
                f"共{len(repeated)}处，涉及正文第{span}页，{'；'.join(detail)}，疑似重复页",
            )
        )
    return items


def _cn_to_int(value: str) -> int:
    """中文数字/阿拉伯数字转整数"""
    value = value.strip()
    if not value:
        return 0
    if value.isdigit():
        return int(value)
    if value == "十":
        return 10
    if "十" in value:
        left, _, right = value.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    return _CN_DIGITS.get(value, 0)


def _floor_items(text: str, offset: int = 0) -> List[Dict[str, str]]:
    """核对“楼层号”是否超过报告总层数"""
    items: List[Dict[str, str]] = []
    totals: List[int] = []
    for pattern in _TOTAL_FLOOR_PATTERNS:
        for match in pattern.finditer(text):
            value = _cn_to_int(match.group(1))
            if value > 0:
                totals.append(value)
    if not totals:
        return items
    max_total = max(totals)
    for match in _FLOOR_NO_PATTERN.finditer(text):
        floor_no = _cn_to_int(match.group(1))
        if floor_no <= max_total:
            continue
        snippet = _snippet(text, match.start(), match.end())
        items.append(
            _rule_item(
                _page_of(text, match.start(), offset),
                "逻辑矛盾",
                f"“{snippet}”中楼层号为{floor_no}层，但报告总层数为{max_total}层，楼层号超出总层数",
            )
        )
    return items


def _rule_based_items(text: str) -> List[Dict[str, str]]:
    """汇总确定性规则检查结果（页码/描述中的页号统一按正文页序输出）"""
    if not text:
        return []
    offset = _body_offset(_page_layout(text))
    items: List[Dict[str, str]] = []
    items.extend(_typo_items(text, offset))
    items.extend(_empty_quote_items(text, offset))
    items.extend(_empty_slot_items(text, offset))
    items.extend(_qty_items(text, offset))
    items.extend(_page_number_items(text))
    items.extend(_page_missing_items(text))
    items.extend(_blank_duplicate_page_items(text))
    items.extend(_floor_items(text, offset))
    return items


# 系统性同类异常合并白名单：页码、页眉页脚只保留一条
_MERGE_ITEM_TYPES = {"页码异常", "页眉页脚异常"}

# 从 summary 中提取页号，供合并摘要列出涉及页范围
_SUMMARY_PAGE_NO_RE = re.compile(r"第\s*(\d+)\s*页")


def _merge_bucket(item: Dict[str, Any]) -> str:
    """判断条目是否属于可合并的系统性同类异常，返回合并桶名（不属于则返回空串）

    合并白名单只认 type，但模型输出的 type 常漂移为「格式异常/字段不一致/逻辑矛盾」，
    因此增加 field+summary 关键词兜底，作为最后一道防线。
    """
    type_name = str(item.get("type", "") or "").strip()
    field = str(item.get("field", "") or "")
    text = f"{field}{item.get('summary', '')}"
    # 页码书写形式类问题（拆断/格式/位置）与值错误不是同一处缺陷，不并入页码合并桶，
    # 否则会被「标错页码」的合并摘要吞掉而丢失
    if any(hint in text for hint in _PAGE_FORM_HINTS) and ("页码" in text or "页脚" in text or "页眉" in text):
        return ""
    if "总页数" in text and (type_name in _MERGE_ITEM_TYPES or _is_page_scoped(field) or "页码" in text):
        # 提示词 P1.2：总页数错单独成条、不按页合并、不列页范围，
        # 因此必须在白名单归一之前拆桶，否则会被 X 值错条目吞并
        return "页码异常·总页数"
    if type_name in _MERGE_ITEM_TYPES:
        return type_name
    # 白名单外 type（如「页眉页脚顺序错误」）先归一，避免模型自造 type 逃出合并
    normalized = _normalize_page_type(type_name)
    if normalized:
        return normalized
    page_scoped = _is_page_scoped(field)
    if page_scoped and _PAGE_FOOTER_TEXT_RE.search(text):
        # 「第X页 共Y页」这类页脚/页眉内容形式，属于页眉页脚桶
        return "页眉页脚异常"
    if "页眉" in text:
        return "页眉页脚异常"
    if "页码" in text or "页脚标" in text or "页脚数字" in text:
        return "页码异常"
    if "页脚" in text:
        return "页眉页脚异常"
    if page_scoped and any(hint in text for hint in _PAGE_ORDER_HINTS) and _PAGE_NO_TEXT_RE.search(text):
        return "页眉页脚异常"
    return ""


def _collect_page_refs(group: List[Dict[str, Any]]) -> List[int]:
    """收集同组条目中出现的页号（升序去重）"""
    pages: List[int] = []
    for entry in group:
        text = f"{entry.get('field', '')}{entry.get('summary', '')}"
        for matched in _SUMMARY_PAGE_NO_RE.findall(text):
            try:
                value: int = int(matched)
            except (TypeError, ValueError):
                continue
            if value not in pages:
                pages.append(value)
    pages.sort()
    return pages


def _page_ref_hint(pages: List[int]) -> str:
    """把页号列表压缩为「，涉及正文第2、3、5-8页」形式，保留可追溯性"""
    if not pages:
        return ""
    return f"，涉及正文第{_page_span_text(pages)}页"


# 已按「共N处，涉及正文第A-B页，如……」口径合并过的摘要
_COUNTED_SUMMARY_RE = re.compile(r"^共\s*\d+\s*处")


def _merge_summary(group: List[Dict[str, Any]]) -> str:
    """把同组条目压成一条摘要，避免出现「共1处，涉及…，如共246处，涉及…」的嵌套

    模型已按新口径合并过的摘要直接沿用；否则补「共N处，涉及正文第A-B页，如……」前缀。
    """
    heads: List[str] = []
    for entry in group:
        head = str(entry.get("summary", "") or "").strip()
        if head:
            heads.append(head)
    if not heads:
        return ""
    for head in heads:
        if _COUNTED_SUMMARY_RE.match(head) and "涉及正文第" in head:
            return head
    pages = _collect_page_refs(group)
    # 全量列出每处明细，不省略（仅以首条示例会丢失其余问题）
    return f"共{len(group)}处{_page_ref_hint(pages)}：{'；'.join(heads)}"


def _collapse_repeated_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """页码/页眉页脚的系统性同类异常合并，避免逐页罗列造成冗长

    口径与提示词 P1 一致：总页数错单独成条、不按页合并；
    X 值错/跳重与页眉页脚类各自全篇合并为 1 条，摘要写「共N处，涉及正文第A-B页，如……」。
    """
    merged: List[Dict[str, Any]] = []
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    order: List[str] = []
    for item in items:
        bucket = _merge_bucket(item)
        if not bucket:
            merged.append(item)
            continue
        if bucket not in grouped:
            order.append(bucket)
        grouped.setdefault(bucket, []).append(item)
    for bucket in order:
        group = grouped[bucket]
        type_name = "页码异常" if bucket.startswith("页码") else "页眉页脚异常"
        field_label = "页码" if type_name == "页码异常" else "页眉页脚"
        if len(group) == 1:
            single: Dict[str, Any] = dict(group[0])
            single["type"] = type_name
            single["field"] = field_label
            merged.append(single)
            continue
        if bucket == "页码异常·总页数":
            # 总页数不按页合并、不列页范围，优先保留含「总页数」口径的条目
            candidate: Dict[str, Any] = group[0]
            for entry in group:
                if "总页数" in str(entry.get("summary", "")):
                    candidate = entry
                    break
            merged.append(
                {
                    "field": field_label,
                    "match": "不通过",
                    "summary": str(candidate.get("summary", "") or "").strip(),
                    "type": type_name,
                }
            )
            continue
        merged.append(
            {
                "field": field_label,
                "match": "不通过",
                "summary": _merge_summary(group),
                "type": type_name,
            }
        )
    return merged


_COVER_PAGE_MARK_RE = re.compile(r"【\s*第\s*1\s*页\s*】")
_SECOND_PAGE_MARK_RE = re.compile(r"【\s*第\s*2\s*页\s*】")

# 封面页的其它常见写法（模型常写成「报告首页顶部…（第1页）」，不含「封面」二字）
_COVER_PAGE_KEYWORDS: Tuple[str, ...] = ("封面", "扉页", "报告首页", "首页", "封面页")
# 封面字段（与「报告封面内容审核」节点的比对字段一致），用于识别只写「第1页/页首」的封面条目
_COVER_FIELD_KEYWORDS: Tuple[str, ...] = (
    "报告编号",
    "工程名称",
    "委托单位",
    "检测单位",
    "样品名称",
    "检测类别",
    "签发日期",
    "检测项目",
)
# 封面版式位置提示：出现在这些位置上的封面字段问题归属封面审核
_COVER_POSITION_HINTS: Tuple[str, ...] = ("顶部", "页首", "抬头", "扉页")
_FIRST_PAGE_TEXT_RE = re.compile(r"第\s*1\s*页|第一页|P\s*1\b", re.IGNORECASE)


def _is_first_page_item(item: Dict[str, Any], text: str) -> bool:
    """条目是否指向物理第 1 页（封面页）：优先看页码字段，其次看文本里的「第1页」"""
    page = str(item.get("page") or item.get("pages") or "").strip()
    if page == "1":
        return True
    return bool(_FIRST_PAGE_TEXT_RE.search(text))


def is_cover_item(item: Dict[str, Any], has_cover: bool = False) -> bool:
    """判断审核条目是否针对封面页（封面由「封面审核」节点单独审核，格式审核不重复判定）

    has_cover 为 True（报告确实识别到封面）时，除显式写「封面」的条目外，
    把「首页/页首/第1页顶部」上的封面字段类条目（如「报告首页顶部报告编号字段为空（第1页）」）
    也归入封面审核，避免同一问题在格式审核与封面审核两处重复判定。
    """
    if not isinstance(item, dict):
        return False
    field = str(item.get("field", "") or "")
    summary = str(item.get("summary", "") or "")
    text = f"{field}{summary}"
    # 显式指向封面页的写法（封面/扉页/报告首页/首页）一律归封面审核
    if any(keyword in text for keyword in _COVER_PAGE_KEYWORDS):
        return True
    if not has_cover:
        return False
    if not _is_first_page_item(item, text):
        return False
    if any(hint in text for hint in _COVER_POSITION_HINTS):
        return True
    return any(keyword in field for keyword in _COVER_FIELD_KEYWORDS)


def drop_cover_items(items: List[Dict[str, Any]], has_cover: bool = False) -> List[Dict[str, Any]]:
    """过滤封面相关条目，保证格式审核范围不含封面"""
    return [item for item in items if isinstance(item, dict) and not is_cover_item(item, has_cover)]


def strip_cover_page(text: str) -> str:
    """从全文文本中剔除封面页（【第1页】段），避免格式审核重复判断封面字段"""
    if not isinstance(text, str) or not text:
        return ""
    match = _COVER_PAGE_MARK_RE.search(text)
    if not match:
        return text
    start = match.start()
    rest = text[start:]
    second = _SECOND_PAGE_MARK_RE.search(rest)
    end = start + second.start() if second else len(text)
    stripped = text[:start] + text[end:]
    # 只有封面一页时不做剔除，避免把整篇文本清空
    return stripped if stripped.strip() else text


def _to_content_payload(
    result: Dict[str, Any],
    extra_items: List[Dict[str, str]] | None = None,
    has_cover: bool = False,
    table_fields: Dict[str, Any] | None = None,
    extraction_quality: Any = None,
    report_text: str = "",
    candidates: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """将大模型审核结果转换为 rptContentAudit 结构化对象（label + status + details）

    输入兼容：模型可直接按新结构返回 details[index/reviewContent/reviewValue/subStatus/summary]，
    也可返回历史结构 non_compliant_items[aNo/field/type/match/summary]。
    table_fields / extraction_quality 非空时对「字段缺失/空括号空项」类条目做真假缺失交叉校验（E）。
    """
    raw_items: List[Dict[str, Any]] = read_items(result)
    if not raw_items:
        # 兼容个别模型返回中文键「审核内容」
        raw_items = read_items({"details": result.get("审核内容")})
    owner_flags = _page_owner_flags(list(extra_items or []))
    items: List[Dict[str, Any]] = []
    for raw in raw_items:
        if str(raw.get("match", "") or "") != "不通过":
            continue
        field = str(raw.get("field", "") or "").strip()
        if not field:
            field = UNNAMED_FIELD
        field = _mask_internal_names(field)
        summary = _mask_internal_names(str(raw.get("summary", "") or "").strip())
        if not summary:
            summary = f"{field}不通过"
        if _is_footer_label_item(field, summary):
            # 页脚页码标注类问题由规则统一判定，模型条目丢弃
            continue
        if _is_page_continuity_item(field, summary, owner_flags.get("blank", False), owner_flags.get("duplicate", False)):
            # 页码连续性/缺页/重号/空白页/重复页由规则统一判定（单一 owner），模型条目丢弃
            continue
        type_name = str(raw.get("type", "") or "").strip()
        if type_name not in TYPE_ENUM:
            type_name = _normalize_page_type(type_name) or _infer_type(field, summary)
        items.append(
            {
                "field": field,
                "match": "不通过",
                "summary": summary,
                "type": type_name,
            }
        )
    # 合并确定性规则检查结果，按 field+type+summary 去重，避免模型与规则重复报同一问题
    for raw in extra_items or []:
        items.append(
            {
                "field": str(raw.get("field", "") or "").strip() or "全文",
                "match": "不通过",
                "summary": str(raw.get("summary", "") or "").strip(),
                "type": str(raw.get("type", "") or "").strip() or "其他",
            }
        )
    unique_items: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str, str]] = set()
    for item in items:
        key = (str(item.get("field", "")), str(item.get("type", "")), str(item.get("summary", "")))
        if key in seen:
            continue
        seen.add(key)
        unique_items.append(item)
    # 仅描述页脚书写先后的条目不属于不符合项，先剔除再合并，避免合并后仍带顺序类措辞
    unique_items = [item for item in unique_items if not _is_order_only_item(item)]
    # 空括号/空项被模型误归为「字段缺失」时改判为格式异常（S11 口径）
    unique_items = _reclassify_missing_field_items(unique_items)
    # 页码/页眉页脚类问题合并为一条，避免逐页罗列
    unique_items = _collapse_repeated_items(unique_items)
    # 错别字等语言类问题按「类」聚合为一条（details 保留逐处明细）
    unique_items = merge_language_items(unique_items)
    # 空括号/空项全篇合并为一条，避免同一段落多处空槽各占一条
    unique_items = _merge_empty_slot_items(unique_items)
    # 封面字段缺失/不一致由「封面审核」节点判定：合并后再过滤一次，避免合并摘要重新引入封面条目
    unique_items = drop_cover_items(unique_items, has_cover)
    # 整页抽取不可靠（文本顺序错乱 + 该页字段缺失条目 ≥ 阈值）→ 整体抑制，不逐条产出待确认
    unique_items = _suppress_page_wide_extraction_missing(unique_items, extraction_quality)
    # 真缺失 / 假缺失分流：表格结构化有值而文本层为空 → 抑制/降级（版式或抽取问题）
    unique_items = _resolve_layout_missing(
        unique_items, table_fields or {}, extraction_quality, report_text, candidates
    )
    # 多列表格页上的「错位类」结论：文本层按视觉行拼接造成的抽取伪影，按口径直接剔除
    unique_items = _adjudicate_sequence_gap_items(unique_items, extraction_quality, report_text)
    unique_items = _result_value_recall_items(unique_items, extraction_quality, report_text)
    unique_items = _downgrade_table_layout_items(unique_items, extraction_quality, report_text, drop=True)
    # 模型自述「无需处置/属抽取伪影」却仍标不通过的条目按口径丢弃
    unique_items = _drop_self_dismissed_items(unique_items)
    # 表格页上的「重复页/正文完全一致」属页码规则越界判定，丢弃
    unique_items = _drop_page_rule_items(unique_items, extraction_quality)
    # 语言类结论产出前逐处核验依据（空 diff 错别字 / 抽取失真与无依据的语句不通）
    unique_items = _drop_unverifiable_language_items(unique_items, report_text)
    # 单元格原文为占位符（/ — 无 等，表示该栏不适用）却判字段缺失的条目，按口径丢弃
    unique_items = _drop_placeholder_absence_items(unique_items, report_text)
    for index, item in enumerate(unique_items, start=1):
        item["aNo"] = index
    raw_status = str(result.get("status") or "").strip()
    # 顺序类条目被剔除后可能已无非合规项，此时不应再维持「不通过」（否则出现不通过却 0 条的矛盾）
    status = _status_with_pending(raw_status, unique_items)
    # 对外结构：label + status(通过/不通过/待确认) + details[index/reviewContent/reviewValue/subStatus/summary]
    return build_content_audit_payload(slim_audit_items(unique_items), status, CONTENT_AUDIT_LABEL)


def _key_text(value: Any) -> str:
    """归一化文本用于去重"""
    return re.sub(r"[\s，。；：、（）()《》【】\[\]\"'“”‘’,.:;!?\-_/]+", "", str(value or "")).lower()


def _build_chunked_payload(
    chunk_items: List[Dict[str, Any]],
    rule_items: List[Dict[str, Any]],
    coverage: Dict[str, Any],
    has_cover: bool = False,
    table_fields: Dict[str, Any] | None = None,
    extraction_quality: Any = None,
    report_text: str = "",
    candidates: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """分片模式下的结论组装：规则项优先，与分片项去重合并，同类系统性问题只保留一条

    与整篇模式的差别：分片项已完成归一与同类合并，这里不再调用 `_to_content_payload`
    的「页脚标注一律丢弃」过滤，避免把分片扫描发现的页眉页脚内容问题误删。
    """
    items: List[Dict[str, Any]] = []
    seen: set = set()
    merged_types: set = set()

    def push(raw: Dict[str, Any]) -> None:
        field = _mask_internal_names(str(raw.get("field", "") or "").strip()) or UNNAMED_FIELD
        summary = _mask_internal_names(str(raw.get("summary", "") or "").strip())
        if not summary:
            return
        type_raw = str(raw.get("type", "") or "").strip()
        type_name = type_raw if type_raw in TYPE_ENUM else (_normalize_page_type(type_raw) or _infer_type(field, summary))
        # 页码/页眉页脚属系统性问题：按合并桶去重（总页数与页序号错误分属不同桶，避免互相顶掉）
        merge_key = _merge_bucket({"type": type_name, "field": field, "summary": summary})
        if merge_key:
            if merge_key in merged_types:
                return
            merged_types.add(merge_key)
        key = (_key_text(field), type_name, _key_text(summary))
        if key in seen:
            return
        seen.add(key)
        exact_page = str(raw.get("page", "") or "").strip()
        span_pages = str(raw.get("pages", "") or "").strip()
        # 精确页码优先，分片页范围保留在 pages，便于上下游区分「具体位置」与「扫描范围」
        item: Dict[str, Any] = {
            "field": field,
            "match": "不通过",
            "summary": summary,
            "type": type_name,
            "page": exact_page or span_pages,
            "pages": span_pages or exact_page,
        }
        count = raw.get("count")
        if isinstance(count, int) and count > 1:
            item["count"] = count
        details = raw.get("details")
        if isinstance(details, list) and details:
            item["details"] = details
        items.append(normalize_page(item))

    # 确定性规则结论优先（页码连续性等只有通读全文才能判定的问题）
    for raw in rule_items:
        if isinstance(raw, dict):
            push(raw)
    # 空括号/空项被模型误归为「字段缺失」时改判为格式异常（S11 口径）
    chunk_items = _reclassify_missing_field_items(chunk_items)
    owner_flags = _page_owner_flags(rule_items)
    for raw in chunk_items:
        if not isinstance(raw, dict):
            continue
        # 页码连续性/缺页/重号/空白页/重复页由规则统一判定，模型条目丢弃（书写形式矛盾仍保留）
        if _is_page_continuity_item(
            str(raw.get("field", "") or ""),
            str(raw.get("summary", "") or ""),
            owner_flags.get("blank", False),
            owner_flags.get("duplicate", False),
        ):
            continue
        push(raw)

    # 错别字等语言类问题按「类」聚合为一条（details 保留逐处明细）
    items = merge_language_items(items)
    # 空括号/空项全篇合并为一条，避免同一段落多处空槽各占一条
    items = _merge_empty_slot_items(items)
    # 封面页条目（含「首页/第1页顶部」写法）归「封面审核」节点判定，此处统一剔除
    items = drop_cover_items(items, has_cover)
    # 整页抽取不可靠（文本顺序错乱 + 该页字段缺失条目 ≥ 阈值）→ 整体抑制，不逐条产出待确认
    items = _suppress_page_wide_extraction_missing(items, extraction_quality)
    # 真缺失 / 假缺失分流：表格结构化有值而文本层为空 → 抑制/降级（版式或抽取问题）
    items = _resolve_layout_missing(items, table_fields or {}, extraction_quality, report_text, candidates)
    # 表格页上的「编号/序号跳号」类结论：文本层编号序列不可信，直接剔除（不留待确认噪音）
    items = _adjudicate_sequence_gap_items(items, extraction_quality, report_text)
    # 多列表格页上的「错位类」结论：文本层按视觉行拼接造成的抽取伪影，按口径直接剔除
    items = _result_value_recall_items(items, extraction_quality, report_text)
    items = _downgrade_table_layout_items(items, extraction_quality, report_text, drop=True)
    # 模型自述「无需处置/属抽取伪影」却仍标不通过的条目按口径丢弃
    items = _drop_self_dismissed_items(items)
    # 表格页上的「重复页/正文完全一致」属页码规则越界判定，丢弃
    items = _drop_page_rule_items(items, extraction_quality)
    # 语言类结论产出前逐处核验依据（空 diff 错别字 / 抽取失真与无依据的语句不通）
    items = _drop_unverifiable_language_items(items, report_text)
    # 单元格原文为占位符（/ — 无 等，表示该栏不适用）却判字段缺失的条目，按口径丢弃
    items = _drop_placeholder_absence_items(items, report_text)
    for index, item in enumerate(items, start=1):
        item["aNo"] = index
    failed_chunks = int(coverage.get("failed_chunks", 0) or 0)
    fail_count = sum(1 for item in items if _normalize_match(item.get("match")) == "不通过")
    if fail_count > 0:
        status = "不通过"
    elif items or failed_chunks > 0:
        # 存在未成功扫描的分片时保留降级信号，出口为「待确认」（三态：通过/不通过/待确认）
        status = "待确认"
    else:
        status = "通过"
    payload = build_content_audit_payload(slim_audit_items(items), status, CONTENT_AUDIT_LABEL)
    if failed_chunks > 0:
        # 覆盖不完整的信息以诊断字段留存，不影响 status 取值
        payload["partial_scan"] = True
        payload["error"] = f"部分分片未成功扫描（{failed_chunks} 片），内容格式结论可能不完整"
    return payload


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


def _report_has_no_body_text(report_text: str) -> bool:
    """报告全文是否「完全没有可读正文」（空白报告页 / 空文本）

    与「内容连续性」审核里的空白页判定同源（依赖页脚页码标注 + 去页码行后的可见字符数），但口径不同：
    - 这里只判「整份报告都没有正文」→ 整份报告判为无效（InvalidRpt.status=0）
    - 部分页空白仍由「内容连续性」审核作为格式问题上报，不判整份报告无效
    页脚无页码标注（扫描件/图片页）时不做空白判定，避免把插图页误判为空白。
    """
    stripped = report_text.strip()
    if not stripped:
        return True
    pages = _page_body_texts(report_text)
    labeled: List[Tuple[int, str]] = [
        (printed, body) for _physical, printed, body in pages if isinstance(printed, int)
    ]
    if labeled:
        for _printed, body in labeled:
            visible = re.sub(r"\s+", "", body)
            if len(visible) >= _BLANK_PAGE_MIN_CHARS or _looks_like_figure_page(body):
                return False
        return True
    residual = _PAGE_MARKER_RE.sub("", stripped)
    return len(re.sub(r"\s+", "", residual)) < MIN_VALID_TEXT_LEN


def _report_valid(report_text: str, report_data: Any) -> bool:
    """报告是否「存在且有效」：有可读正文，且（文本长度达标或结构化抽取有有效字段）

    空白报告（所有页均无可读正文）即使结构化抽取里有分页等结构信息也判为无效，
    输出 InvalidRpt={"status":"0","message":"报告文件无效"} 并跳过文档内容类审核。
    """
    if _report_has_no_body_text(report_text):
        return False
    if len(report_text.strip()) >= MIN_VALID_TEXT_LEN:
        return True
    return _has_structured_content(report_data)


def _drop_cover_from_result(result: Dict[str, Any], has_cover: bool = False) -> Dict[str, Any]:
    """从大模型结果中剔除封面类条目（封面由封面审核节点单独审核）

    兼容模型返回新结构 details 与历史结构 non_compliant_items，写回时保留原有键名。
    """
    if not isinstance(result, dict):
        return result
    for key in ("details", "non_compliant_items"):
        items = result.get(key)
        if isinstance(items, list):
            result = dict(result)
            result[key] = drop_cover_items(items, has_cover)
            return result
    return result


def format_audit_node(state: FormatAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> FormatAuditOutput:
    """
    title: 报告文档内容格式审核
    desc: 先判定报告是否「存在且有效」（需有可读正文：空白报告/无正文即判无效；有正文时再按文本长度达标或结构化抽取有内容判定），输出 InvalidRpt（JSON 字符串：{"status":"0","message":"正常"} 正常 / {"status":"2","message":"报告文件无效"} 报告文件无效；上游已定稿为「未获取到报告文件」时原样透传 {"status":"1","message":"未获取到报告文件"}，不降级为无效，整份报告各页均无正文（空白报告页）也归为无效）；报告无效时跳过审核并返回「无法判定」。报告有效时按"已解析文本 > 知识库 > 重新解析URL"的顺序获取报告内容，审核文档内容与格式（页眉页脚、页码连续性、必要章节完整性、章节序号、章节编排逻辑、排版格式；不含封面页，封面由封面审核节点单独审核）以及错别字、语句通顺性、前后一致性等语言文字与逻辑问题，输出 rptContentAudit（JSON 字符串：{"label":"报告文档内容格式审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":审核内容,"reviewValue":审核内容的值,"subStatus":"通过/不通过/待确认","summary":说明}]}，数据缺失无法判定、大模型未参与、报告无效导致未执行等情形一律判待确认）。文档主解析只在 extract_inputs 节点执行一次。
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
    # 三态：0=正常 / 1=未获取到报告文件 / 2=报告文件无效
    # 「未获取到报告文件」由上游（入参校验 / 报告侧抽取汇聚）定稿，此处原样沿用，避免被降级成「文件无效」
    if read_flag_status(state.InvalidRpt) == FLAG_NOT_FOUND:
        invalid_flag: str = state.InvalidRpt.strip()
    else:
        invalid_flag = json.dumps(
            {"status": "0", "message": "正常"} if valid else {"status": "2", "message": "报告文件无效"},
            ensure_ascii=False,
        )
    if not valid:
        logger.warning(
            "文档内容格式审核：报告缺失或未解析出有效内容（文本 %d 字符），跳过审核",
            len(report_text.strip()),
        )
        # 报告无效 → 文档内容格式审核未执行，判待确认（不静默判通过）
        payload: Dict[str, Any] = build_content_audit_payload([], "待确认", CONTENT_AUDIT_LABEL)
        return FormatAuditOutput(
            rptContentAudit=json.dumps(payload, ensure_ascii=False),
            InvalidRpt=invalid_flag,
        )

    # 封面由「封面审核」节点单独审核，格式审核范围不含封面；页码基准仍按全文计算
    has_cover = cover_enabled(state.hasCover)

    # 确定性规则始终扫全文（零 token，可判定页码连续性、错别字词表等）
    rule_items = drop_cover_items(_rule_based_items(report_text), has_cover)
    if rule_items:
        logger.info("文档内容格式审核：确定性规则命中 %d 项", len(rule_items))

    # ---- 分片模式：全文已由 chunk_scan 分片扫描过一遍，这里不再整篇入模 ----
    scan_coverage: Dict[str, Any] = state.scanCoverage if isinstance(state.scanCoverage, dict) else {}
    scanned_chunks = int(scan_coverage.get("scanned_chunks", 0) or 0)
    if scanned_chunks > 0:
        chunk_items: List[Dict[str, Any]] = [
            item
            for item in (state.chunkIssues if isinstance(state.chunkIssues, list) else [])
            if isinstance(item, dict) and str(item.get("scope", "") or "format") in ("format", "language")
        ]
        chunk_items = drop_cover_items(chunk_items, has_cover)
        table_fields: Dict[str, Any] = dict(state.reportTableFields) if isinstance(state.reportTableFields, dict) else {}
        extraction_quality: Dict[str, Any] = (
            dict(state.extractionQuality) if isinstance(state.extractionQuality, dict) else {}
        )
        payload = _build_chunked_payload(
            chunk_items,
            rule_items,
            dict(scan_coverage),
            has_cover,
            table_fields,
            extraction_quality,
            report_text,
            dict(state.reportCandidates) if isinstance(state.reportCandidates, dict) else {},
        )
        logger.info(
            "文档内容格式审核完成（分片模式）: 覆盖 %d 片 / 共 %s 片, status=%s, 非合规审核项=%d",
            scanned_chunks,
            scan_coverage.get("total_chunks", ""),
            payload.get("status"),
            len(payload.get("details", [])),
        )
        return FormatAuditOutput(
            rptContentAudit=json.dumps(payload, ensure_ascii=False),
            InvalidRpt=invalid_flag,
        )

    # ---- 回退模式：无分片结果时沿用整篇审核（字段级片段：开头 + 锚点窗口 + 结尾） ----
    llm_text = strip_cover_page(report_text) if has_cover else report_text
    # 输入瘦身：整篇正文（可达数万字）替换为「开头 + 关键字段锚点 + 结尾」片段，
    # 覆盖度按片段内页码标记统计，避免整篇透传导致单次调用成本失控
    prompt_text: str = field_level_excerpt(
        llm_text,
        head_chars=FALLBACK_HEAD_CHARS,
        tail_chars=FALLBACK_TAIL_CHARS,
        anchor_chars=FALLBACK_ANCHOR_CHARS,
    )
    # 表格视图随抽取质量下传（正文已剥离，避免字段抽取误读表头）：回退整篇审核时按页补回，
    # 供表内判定使用；总量设上限，防止多页表格把回退片段重新撑大
    fallback_quality: Dict[str, Any] = state.extractionQuality if isinstance(state.extractionQuality, dict) else {}
    fallback_views: Any = fallback_quality.get("table_views")
    if isinstance(fallback_views, dict) and fallback_views:
        view_blocks: List[str] = []
        view_chars = 0
        for raw_page in sorted(fallback_views, key=lambda k: str(k)):
            view_text = str(fallback_views.get(raw_page) or "").strip()
            if not view_text:
                continue
            if view_chars + len(view_text) > 20000:
                logger.info("回退模式表格视图超出 20000 字符上限，其余页视图省略（仍由数值回查守卫兜底）")
                break
            view_blocks.append(f"【第{raw_page}页·表格视图】\n{view_text}")
            view_chars += len(view_text)
        if view_blocks:
            prompt_text = f"{prompt_text}\n\n" + "\n\n".join(view_blocks)
            logger.info("回退模式已附加表格视图：%d 页 / %d 字符", len(view_blocks), view_chars)
    logger.info(
        "文档内容格式审核回退模式输入瘦身：原文 %d 字符 → 片段 %d 字符（压缩 %.1f%%）",
        len(llm_text),
        len(prompt_text),
        (1 - len(prompt_text) / max(1, len(llm_text))) * 100,
    )
    result, llm_error = safe_call_review_llm(
        ctx, config,
        # 提示词模板变量名为 reportData（与 config/format_audit_llm_cfg.json 口径一致）
        {"reportText": prompt_text, "reportData": state.reportData, "structured_data": state.reportData},
    )
    if llm_error:
        logger.error("文档内容格式审核调用大模型失败: %s", llm_error)
    table_fields = dict(state.reportTableFields) if isinstance(state.reportTableFields, dict) else {}
    extraction_quality = dict(state.extractionQuality) if isinstance(state.extractionQuality, dict) else {}
    candidates = dict(state.reportCandidates) if isinstance(state.reportCandidates, dict) else {}
    payload = _to_content_payload(
        _drop_cover_from_result(result, has_cover),
        rule_items,
        has_cover,
        table_fields,
        extraction_quality,
        report_text,
        candidates,
    )
    if llm_error and payload.get("status") == "通过":
        # 大模型未参与且规则未命中时不得判定通过，降级为待确认并暴露原因
        payload["status"] = "待确认"
        payload["error"] = f"大模型调用失败：{llm_error}"

    logger.info(
        "文档内容格式审核完成: status=%s, 非合规审核项=%d",
        payload.get("status"),
        len(payload.get("details", [])),
    )
    return FormatAuditOutput(
        rptContentAudit=json.dumps(payload, ensure_ascii=False),
        InvalidRpt=invalid_flag,
    )

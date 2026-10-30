"""审核节点：报告文档内容格式审核（含错别字与语言逻辑审核）"""
import json
import logging
import re
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import FormatAuditInput, FormatAuditOutput
from graphs.nodes._llm_helper import call_review_llm, safe_call_review_llm
from graphs.nodes._audit_utils import clip_for_llm
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._issue_merge_helper import merge_language_items, normalize_page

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
    模型侧条目一律丢弃，避免同一问题出现两套口径或逐页罗列。
    """
    text = f"{field}{summary}"
    if not _is_page_scoped(field):
        return False
    return "页脚" in text or "页码标注" in text or bool(_PAGE_FOOTER_TEXT_RE.search(text))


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


def _page_of(text: str, pos: int) -> str:
    """返回文本位置所在的页码标记（无标记时返回“全文”）"""
    page = ""
    for match in _PAGE_MARKER_RE.finditer(text, 0, max(pos, 0)):
        page = f"第{match.group(1)}页"
    return page or "全文"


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


def _typo_items(text: str) -> List[Dict[str, str]]:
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
                    _page_of(text, match.start()),
                    "错别字",
                    f"“{snippet}”中“{wrong}”应为“{right}”",
                )
            )
    return items


def _empty_quote_items(text: str) -> List[Dict[str, str]]:
    """检测空引号/空括号，提示疑似内容漏填"""
    items: List[Dict[str, str]] = []
    for pattern in _EMPTY_QUOTE_PATTERNS:
        for match in pattern.finditer(text):
            snippet = _snippet(text, match.start(), match.end())
            items.append(
                _rule_item(
                    _page_of(text, match.start()),
                    "格式异常",
                    f"“{snippet}”中出现空引号，疑似内容漏填",
                )
            )
    return items


def _qty_items(text: str) -> List[Dict[str, str]]:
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
                    _page_of(text, match.start()),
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


def _page_number_items(text: str) -> List[Dict[str, str]]:
    """按「【第N页】」标记核对页脚标注页码/总页数"""
    mismatch_pages: List[int] = []
    total_mismatch_pages: List[int] = []
    declared_totals: List[int] = []
    markers = list(_PAGE_MARKER_RE.finditer(text))
    if not markers:
        return []
    total_pages = len(markers)
    for idx, marker in enumerate(markers):
        actual = int(marker.group(1))
        start = marker.end()
        end = markers[idx + 1].start() if idx + 1 < len(markers) else len(text)
        page_text = text[start:end]
        head = page_text[:120]
        tail = page_text[-120:]
        found = False
        for candidate in (head, tail):
            label = _match_page_label(candidate)
            if not label:
                continue
            printed, declared_total, _order, _raw = label
            if printed != actual:
                if actual not in mismatch_pages:
                    mismatch_pages.append(actual)
            if declared_total != total_pages:
                if actual not in total_mismatch_pages:
                    total_mismatch_pages.append(actual)
                if declared_total not in declared_totals:
                    declared_totals.append(declared_total)
            found = True
            break
        if found:
            continue
        # 兼容页脚仅写“第X页”或纯数字页码的常见形式
        tail_lines = [line.strip() for line in page_text.strip().splitlines() if line.strip()]
        if tail_lines:
            last_line = tail_lines[-1]
            simple = re.fullmatch(r"第\s*(\d+)\s*页", last_line)
            pure = re.fullmatch(r"(\d{1,4})", last_line)
            printed_simple = 0
            if simple:
                printed_simple = int(simple.group(1))
            elif pure:
                printed_simple = int(pure.group(1))
            if printed_simple and printed_simple != actual:
                if actual not in mismatch_pages:
                    mismatch_pages.append(actual)
                continue
        fraction = _PAGE_FRACTION_RE.search(tail)
        if not fraction:
            continue
        printed = int(fraction.group(1))
        declared_total = int(fraction.group(2))
        if declared_total > 2000 or printed > declared_total:
            continue
        if printed != actual:
            if actual not in mismatch_pages:
                mismatch_pages.append(actual)
        if declared_total != total_pages:
            if actual not in total_mismatch_pages:
                total_mismatch_pages.append(actual)
            if declared_total not in declared_totals:
                declared_totals.append(declared_total)
    items: List[Dict[str, str]] = []
    if mismatch_pages:
        sample = "、".join(f"第{page}页" for page in mismatch_pages[:5])
        extra = f"，另有 {len(mismatch_pages) - 5} 页同类问题" if len(mismatch_pages) > 5 else ""
        items.append(
            _rule_item(
                "页码",
                "页码异常",
                f"页码标注与实际页序不一致（共 {len(mismatch_pages)} 页，如 {sample}{extra}），请统一核对页脚页码",
            )
        )
    if total_mismatch_pages:
        declared = "、".join(str(total) for total in declared_totals[:3])
        items.append(
            _rule_item(
                "页码",
                "页码异常",
                f"页脚标注总页数为 {declared} 页，文档实际共 {total_pages} 页，总页数标注不一致",
            )
        )
    return items


def _page_missing_items(text: str) -> List[Dict[str, str]]:
    """页脚页码标注缺失的确定性判定（全篇缺失 / 部分页缺失），避免交由模型逐页猜"""
    if not text:
        return []
    markers = list(_PAGE_MARKER_RE.finditer(text))
    if len(markers) >= 2:
        missing: List[int] = []
        for idx, marker in enumerate(markers):
            actual = int(marker.group(1))
            start = marker.end()
            end = markers[idx + 1].start() if idx + 1 < len(markers) else len(text)
            page_text = text[start:end]
            head, tail = page_text[:120], page_text[-120:]
            if any(_match_page_label(candidate) for candidate in (head, tail)):
                continue
            if _PAGE_FRACTION_RE.search(tail):
                continue
            lines = [line.strip() for line in page_text.strip().splitlines() if line.strip()]
            if lines and (
                re.fullmatch(r"第\s*\d+\s*页", lines[-1]) or re.fullmatch(r"\d{1,4}", lines[-1])
            ):
                continue
            missing.append(actual)
        if not missing:
            return []
        if len(missing) == len(markers):
            return [
                _rule_item(
                    "页码",
                    "页码异常",
                    f"全文共 {len(markers)} 页均未标注页码与总页数，无法核实页码连续性及总页数一致性",
                )
            ]
        sample = "、".join(f"第{page}页" for page in missing[:5])
        extra = f" 等 {len(missing)} 页" if len(missing) > 5 else ""
        return [_rule_item("页码", "页码异常", f"部分页缺少页码标注（{sample}{extra}），请统一补齐页脚页码")]
    # 无分页标记（如 DOCX 未按页切分）：仅在长文档且全文找不到任何页码标注时判定
    if len(text) < 3000:
        return []
    if (
        _PAGE_LABEL_PAGE_FIRST_RE.search(text)
        or _PAGE_LABEL_TOTAL_FIRST_RE.search(text)
        or _PAGE_FRACTION_RE.search(text)
    ):
        return []
    return [
        _rule_item(
            "页码",
            "页码异常",
            "全文未标注页码与总页数，无法核实页码连续性及总页数一致性",
        )
    ]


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


def _floor_items(text: str) -> List[Dict[str, str]]:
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
                _page_of(text, match.start()),
                "逻辑矛盾",
                f"“{snippet}”中楼层号为{floor_no}层，但报告总层数为{max_total}层，楼层号超出总层数",
            )
        )
    return items


def _rule_based_items(text: str) -> List[Dict[str, str]]:
    """汇总确定性规则检查结果"""
    if not text:
        return []
    items: List[Dict[str, str]] = []
    items.extend(_typo_items(text))
    items.extend(_empty_quote_items(text))
    items.extend(_qty_items(text))
    items.extend(_page_number_items(text))
    items.extend(_page_missing_items(text))
    items.extend(_floor_items(text))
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
    if type_name in _MERGE_ITEM_TYPES:
        return type_name
    # 白名单外 type（如「页眉页脚顺序错误」）先归一，避免模型自造 type 逃出合并
    normalized = _normalize_page_type(type_name)
    if normalized:
        return normalized
    field = str(item.get("field", "") or "")
    text = f"{field}{item.get('summary', '')}"
    page_scoped = _is_page_scoped(field)
    if page_scoped and _PAGE_FOOTER_TEXT_RE.search(text):
        # 「第X页 共Y页」这类页脚/页眉内容形式，属于页眉页脚桶
        return "页眉页脚异常"
    if "页眉" in text:
        return "页眉页脚异常"
    if "页码" in text or "页脚标" in text or "页脚数字" in text or "总页数" in text:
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
    """把页号列表压缩为「，涉及第2、3、5-8页」形式，保留可追溯性"""
    if not pages:
        return ""
    ranges: List[str] = []
    start: int = pages[0]
    prev: int = pages[0]
    for value in pages[1:]:
        if value == prev + 1:
            prev = value
            continue
        ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
        start = value
        prev = value
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
    return f"，涉及第{'、'.join(ranges)}页"


def _collapse_repeated_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """页码/页眉页脚的系统性同类异常合并为一条，避免逐页罗列造成冗长"""
    merged: List[Dict[str, Any]] = []
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        bucket = _merge_bucket(item)
        if bucket:
            grouped.setdefault(bucket, []).append(item)
        else:
            merged.append(item)
    for type_name, group in grouped.items():
        if len(group) == 1:
            single: Dict[str, Any] = dict(group[0])
            single["type"] = type_name
            merged.append(single)
            continue
        head = str(group[0].get("summary", "") or "").strip()
        field_label = "页码" if type_name == "页码异常" else "页眉页脚"
        summary = f"{head}（同类问题共 {len(group)} 处{_page_ref_hint(_collect_page_refs(group))}）"
        merged.append({"field": field_label, "match": "不通过", "summary": summary, "type": type_name})
    return merged


def _to_contex_payload(result: Dict[str, Any], extra_items: List[Dict[str, str]] | None = None) -> Dict[str, Any]:
    """将大模型审核结果转换为 rptContexAudit 结构化对象（non_compliant_items + status）"""
    items_raw = result.get("审核内容") or result.get("non_compliant_items") or []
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
            field = _mask_internal_names(field)
            summary = _mask_internal_names(str(raw.get("summary", "") or "").strip())
            if not summary:
                summary = f"{field}不通过"
            if _is_footer_label_item(field, summary):
                # 页脚页码标注类问题由规则统一判定，模型条目丢弃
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
    # 页码/页眉页脚类问题合并为一条，避免逐页罗列
    unique_items = _collapse_repeated_items(unique_items)
    # 错别字等语言类问题按「类」聚合为一条（details 保留逐处明细）
    unique_items = merge_language_items(unique_items)
    for index, item in enumerate(unique_items, start=1):
        item["aNo"] = index
    raw_status = str(result.get("status") or "").strip()
    # 顺序类条目被剔除后可能已无非合规项，此时不应再维持「不通过」（否则出现不通过却 0 条的矛盾）
    status = "通过" if not unique_items and _normalize_match(raw_status) == "不通过" else _normalize_status(raw_status, len(unique_items))
    return {
        "non_compliant_items": unique_items,
        "status": status,
    }


# 分片模式下需要按类型合并的系统性问题（与 issue_reduce 保持一致的口径）
_CHUNK_MERGE_TYPES: Tuple[str, ...] = ("页码异常", "页眉页脚异常")


def _key_text(value: Any) -> str:
    """归一化文本用于去重"""
    return re.sub(r"[\s，。；：、（）()《》【】\[\]\"'“”‘’,.:;!?\-_/]+", "", str(value or "")).lower()


def _build_chunked_payload(
    chunk_items: List[Dict[str, Any]],
    rule_items: List[Dict[str, Any]],
    coverage: Dict[str, Any],
) -> Dict[str, Any]:
    """分片模式下的结论组装：规则项优先，与分片项去重合并，同类系统性问题只保留一条

    与整篇模式的差别：分片项已完成归一与同类合并，这里不再调用 `_to_contex_payload`
    的「页脚标注一律丢弃」过滤，避免把分片扫描发现的页眉页脚内容问题误删。
    """
    items: List[Dict[str, Any]] = []
    seen: set = set()
    merged_types: set = set()

    def push(raw: Dict[str, Any]) -> None:
        field = _mask_internal_names(str(raw.get("field", "") or "").strip()) or "未命名审核项"
        summary = _mask_internal_names(str(raw.get("summary", "") or "").strip())
        if not summary:
            return
        type_raw = str(raw.get("type", "") or "").strip()
        type_name = type_raw if type_raw in TYPE_ENUM else (_normalize_page_type(type_raw) or _infer_type(field, summary))
        if type_name in _CHUNK_MERGE_TYPES:
            if type_name in merged_types:
                return
            merged_types.add(type_name)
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
    for raw in chunk_items:
        if isinstance(raw, dict):
            push(raw)

    # 错别字等语言类问题按「类」聚合为一条（details 保留逐处明细）
    items = merge_language_items(items)
    for index, item in enumerate(items, start=1):
        item["aNo"] = index
    failed_chunks = int(coverage.get("failed_chunks", 0) or 0)
    if items:
        status = "不通过"
    elif failed_chunks > 0:
        # 存在未成功扫描的分片时不得判定通过，降级为待确认
        status = "待确认"
    else:
        status = "通过"
    return {
        "non_compliant_items": items,
        "status": status,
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

    # 确定性规则始终扫全文（零 token，可判定页码连续性、错别字词表等）
    rule_items = _rule_based_items(report_text)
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
        payload = _build_chunked_payload(chunk_items, rule_items, dict(scan_coverage))
        logger.info(
            "文档内容格式审核完成（分片模式）: 覆盖 %d 片 / 共 %s 片, status=%s, 非合规项=%d",
            scanned_chunks,
            scan_coverage.get("total_chunks", ""),
            payload.get("status"),
            len(payload.get("non_compliant_items", [])),
        )
        return FormatAuditOutput(
            rptContexAudit=json.dumps(payload, ensure_ascii=False),
            InvalidRpt=invalid_flag,
        )

    # ---- 回退模式：无分片结果时沿用整篇审核（头尾截断 + 覆盖度提示） ----
    result, llm_error = safe_call_review_llm(
        ctx, config,
        {"reportText": clip_for_llm(report_text, title="报告全文"), "structured_data": state.reportData},
    )
    if llm_error:
        logger.error("文档内容格式审核调用大模型失败: %s", llm_error)
    payload = _to_contex_payload(result, rule_items)
    if llm_error and payload.get("status") == "通过":
        # 大模型未参与且规则未命中时不得判定通过，降级为待确认并暴露原因
        payload["status"] = "待确认"
        payload["error"] = f"大模型调用失败：{llm_error}"

    logger.info(
        "文档内容格式审核完成: status=%s, 非合规项=%d",
        payload.get("status"),
        len(payload.get("non_compliant_items", [])),
    )
    return FormatAuditOutput(
        rptContexAudit=json.dumps(payload, ensure_ascii=False),
        InvalidRpt=invalid_flag,
    )

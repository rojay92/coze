"""抽取质量与空槽核实辅助（抽取阶段自检，不让残缺文本直接进审核结论）

职责：
1. `find_empty_slots()`：把「承载位存在、内容为空」的空槽形态结构化定位（页码/原文行/引导词/标签候选），
   供抽取阶段做二次核实，而不是直接交给审核规则当结论；
2. `page_quality_report()`：按页计算抽取质量信号（括号不配平、单字成行、数字单位断行、
   第二通道更完整、空槽未核实等），输出可疑页清单，供审核侧判断「该条结论是否需要人工复核」；
3. `verify_and_fill_empty_slots()`：先用第二通道（docx 全结构文本 / 另一抽取引擎文本）核对，
   核对不到再交 `page_verifier`（页图定向核对）兜底，取到内容即回填，
   消除「原文有内容、抽取后变成空括号」这类误报。

设计原则：只做可验证的还原（同上下文锚点一致才回填），绝不猜测内容；
核对不到就保持原样，由审核侧降级为待确认。
"""
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 页标记（PDF 按页抽取 / 扫描件逐页 OCR 写入）
PAGE_MARKER_RE = re.compile(r"【第(\d+)页】")

# 空槽（空括号/空项）模式：模板占位未填、量值位为空
# 只匹配高精度形态（承载位存在而内容为空），避免把正常句子误判成空槽
EMPTY_SLOT_PATTERNS: Tuple[re.Pattern[str], ...] = (
    # （含 ）/（共 ）/（详见 ）这类括号内只剩引导词，或括号内全空
    re.compile(r"[（(【\[]\s*(?:含|共|包括|详见|如下|附)?\s*[）)】\]]"),
    # “线路长约 。”量值引导词后直接句末标点
    re.compile(r"(?:约)\s*[。；;]"),
    # “共计/合计/全长/总长 。”等总量位为空
    re.compile(r"(?:共计|合计|总计|全长|总长)\s*[。；;]"),
    # “包括/含/详见/如下 。”列举位为空
    re.compile(r"(?:包括|含|详见|如下)\s*[。；;]"),
    # “委托单位：。”冒号后直接句末标点
    re.compile(r"[:：]\s*[。；;]"),
    # “线路长度。”标签 + 判定词后无内容
    re.compile(
        r"(?:长度|宽度|高度|面积|数量|金额|里程|桩号|规格|型号|单位|日期|编号|名称|地址|电话)\s*(?:[:：]|为|是)\s*[。；;]"
    ),
)

# 括号配平
_OPEN_BRACKET_RE = re.compile(r"[（(]")
_CLOSE_BRACKET_RE = re.compile(r"[）)]")
# 空槽里的引导词（用于生成标签候选与回填锚点）
_SLOT_HINT_RE = re.compile(r"[（(【\[]\s*(含|共|包括|详见|如下|附)?\s*[）)】\]]")
# 标签候选：括号前紧邻的中文名词（如“全线长度约9981.918米（含 ）”取到“全线长度”）
_LABEL_TAIL_RE = re.compile(r"([\u4e00-\u9fa5]{2,12})\s*(?:约|为|是|共|全长|总长|达到)?\s*[\d.．]*\s*[^\u4e00-\u9fa5]{0,6}$")
# 数字与单位被空白拆断（“9981.918 米”“360 m m”），是抽取断行的典型信号
_NUM_UNIT_BREAK_RE = re.compile(r"\d\s+(?:米|m|km|公里|吨|t|kg|千克|㎡|平方米|座|个|处|根|台|套|项|mm|毫米|cm|厘米)")
# 单字成行：行内去空白后仅 1-2 个中文字符
_SINGLE_CHAR_LINE_MAX = 2

# 孤标签行：只写了「字段名 + 冒号」，冒号后没有任何值（PDF 文本层顺序错乱的典型形态：
# 「委托单位：」落在页尾，而值「中国建筑第五工程局有限公司」被排到页首）
LONE_LABEL_LINE_RE = re.compile(
    r"^[\u4e00-\u9fa5A-Za-z][\u4e00-\u9fa5A-Za-z0-9（）()·、]{0,13}\s*[:：]\s*$"
)
# 页脚/页码/纯数字行：既不是字段值，也不纳入「孤立值行」判定
_PAGE_NOISE_RE = re.compile(r"^(?:第\s*\d+\s*页(?:\s*[，,、/]?\s*共\s*\d+\s*页)?|共\s*\d+\s*页\s*第\s*\d+\s*页|[-—]?\s*\d+\s*[-—]?)$")
# 章节标题行：形如「第3章」「二、」「3.1 概况」，不当作字段值
_HEADING_RE = re.compile(r"^(?:第[一二三四五六七八九十百\d]+[章节条]|[一二三四五六七八九十]+、|\d+(?:\.\d+)*\s+\S)")
# 孤立值行长度上限（字段值一般不会太长；过长的是正文段落）
ORPHAN_VALUE_MAX_LEN = 40


def is_lone_label_line(line: str) -> bool:
    """是否为「只有标签没有值」的行（如「委托单位：」）"""
    if not isinstance(line, str):
        return False
    text: str = line.strip()
    if not text or len(text) > 16:
        return False
    return bool(LONE_LABEL_LINE_RE.match(text))


def is_orphan_value_line(line: str) -> bool:
    """是否为「没有标签的孤立值行」（如页首单独一行的单位名）

    保守判定：短、不含冒号/分隔符、不是页码页脚、不是章节标题、不含句末标点。
    """
    if not isinstance(line, str):
        return False
    text: str = line.strip()
    if not (2 <= len(text) <= ORPHAN_VALUE_MAX_LEN):
        return False
    if "：" in text or ":" in text or "|" in text or "｜" in text:
        return False
    if any(p in text for p in ("。", "；", ";", "！", "？", "，", ",")):
        return False
    if _PAGE_NOISE_RE.match(text) or _HEADING_RE.match(text):
        return False
    if is_lone_label_line(text):
        return False
    # 至少含 2 个中文或字母，排除纯符号/纯单位行
    masked: str = re.sub(r"[^\u4e00-\u9fa5A-Za-z]", "", text)
    return len(masked) >= 2


def _segments(text: str) -> List[Tuple[int, int, int]]:
    """按【第N页】标记切段，返回 [(起, 止, 页号)]；首个标记之前的内容记为第 0 页"""
    marks: List[Tuple[int, int]] = [
        (match.start(), int(match.group(1))) for match in PAGE_MARKER_RE.finditer(text)
    ]
    if not marks:
        return [(0, len(text), 0)]
    segments: List[Tuple[int, int, int]] = []
    if marks[0][0] > 0:
        segments.append((0, marks[0][0], 0))
    for index, (pos, page_no) in enumerate(marks):
        end: int = marks[index + 1][0] if index + 1 < len(marks) else len(text)
        segments.append((pos, end, page_no))
    return segments


def _page_of_pos(text: str, pos: int) -> int:
    """返回字符位置所在页码（无页标记返回 0）"""
    page_no: int = 0
    for match in PAGE_MARKER_RE.finditer(text, 0, max(pos, 0)):
        page_no = int(match.group(1))
    return page_no


def _line_bounds(text: str, start: int, end: int) -> Tuple[int, int]:
    """返回命中位置所在行的 [起, 止)"""
    line_start: int = text.rfind("\n", 0, start) + 1
    line_end: int = text.find("\n", end)
    if line_end < 0:
        line_end = len(text)
    return line_start, line_end


def _context_before(text: str, start: int, limit: int = 24) -> str:
    """取空槽前的紧邻上下文（去掉换行，用于回填锚点比对）"""
    line_start, _ = _line_bounds(text, start, start)
    fragment: str = text[max(line_start, start - limit):start]
    return re.sub(r"\s+", "", fragment)


def _label_of_context(context: str) -> str:
    """从上下文里推出标签候选（如“全线长度约9981.918米” → “全线长度”）"""
    matched = _LABEL_TAIL_RE.search(context or "")
    if matched:
        return matched.group(1)
    return ""


def find_empty_slots(text: str) -> List[Dict[str, Any]]:
    """结构化定位空槽（空括号/空项），供抽取阶段核实

    返回每项：page（页码，0=无页标记）、line（所在行原文）、matched（命中的空槽形态）、
    hint（括号内引导词）、label（标签候选）、context（命中前上下文，做回填锚点）、
    start/end（字符区间）。
    """
    if not isinstance(text, str) or not text.strip():
        return []
    slots: List[Dict[str, Any]] = []
    spans: List[Tuple[int, int]] = []
    for pattern in EMPTY_SLOT_PATTERNS:
        for match in pattern.finditer(text):
            span: Tuple[int, int] = (match.start(), match.end())
            if any(span[0] < end and start < span[1] for start, end in spans):
                continue
            spans.append(span)
            line_start, line_end = _line_bounds(text, match.start(), match.end())
            line: str = re.sub(r"\s+", " ", text[line_start:line_end]).strip()
            context: str = _context_before(text, match.start())
            hint_matched = _SLOT_HINT_RE.match(match.group(0))
            slots.append(
                {
                    "page": _page_of_pos(text, match.start()),
                    "start": match.start(),
                    "end": match.end(),
                    "matched": match.group(0),
                    "hint": hint_matched.group(1) if hint_matched and hint_matched.group(1) else "",
                    "label": _label_of_context(context),
                    "context": context,
                    "line": line[:160],
                }
            )
    slots.sort(key=lambda item: int(item.get("start", 0) or 0))
    return slots


def bracket_imbalance_pages(text: str) -> List[int]:
    """按页统计未配平的括号（左右数量不等的页视为抽取残缺可疑页）"""
    pages: List[int] = []
    for start, end, page_no in _segments(text):
        segment: str = text[start:end]
        if len(_OPEN_BRACKET_RE.findall(segment)) == len(_CLOSE_BRACKET_RE.findall(segment)):
            continue
        if page_no not in pages:
            pages.append(page_no)
    return pages


# 页级质量阈值
EMPTY_PAGE_CHARS = 20
SINGLE_CHAR_LINES_LIMIT = 2
NUM_UNIT_BREAK_LIMIT = 2
# 第二通道比第一通道多出该比例以上的字符时，判第一通道漏字
ALT_RICHER_RATIO = 1.05
# 多列表格页标记：文本层按视觉行拼接，同一行的多个单元格片段会被压成一行，
# 单元格内换行也会被拆成独立行（如「层」落到下一行），审核侧不得据此判「排版错位」
TABLE_LAYOUT_FLAG = "table_columns"


def _visible_length(text: str) -> int:
    """去空白后的有效字符数"""
    return len(re.sub(r"\s+", "", text or ""))


def _page_stats(text: str) -> List[Dict[str, Any]]:
    """逐页统计抽取质量信号

    首/尾仅剩页标记的片段会被跳过：docx 的页标记写在页尾、PDF 写在页首，
    这两种「孤立页标记」不是真的空页，避免把正常报告误标为空页。
    """
    stats: List[Dict[str, Any]] = []
    segments = _segments(text)
    for index, (start, end, page_no) in enumerate(segments):
        segment: str = text[start:end]
        body: str = PAGE_MARKER_RE.sub("", segment)
        if not _visible_length(body) and index in (0, len(segments) - 1):
            continue
        lines: List[str] = [line.strip() for line in body.split("\n") if line.strip()]
        single_char_lines: int = sum(
            1 for line in lines if 0 < _visible_length(line) <= _SINGLE_CHAR_LINE_MAX
        )
        lone_labels: int = sum(1 for line in lines if is_lone_label_line(line))
        orphan_values: int = sum(1 for line in lines if is_orphan_value_line(line))
        stats.append(
            {
                "page": page_no,
                "chars": _visible_length(body),
                "lines": len(lines),
                "single_char_lines": single_char_lines,
                "numeric_unit_break": len(_NUM_UNIT_BREAK_RE.findall(body)),
                "open_brackets": len(_OPEN_BRACKET_RE.findall(body)),
                "close_brackets": len(_CLOSE_BRACKET_RE.findall(body)),
                "lone_labels": lone_labels,
                "orphan_values": orphan_values,
            }
        )
    return stats


def _alt_page_chars(alt_text: str) -> Dict[int, int]:
    """第二通道的逐页有效字符数（无页标记时返回空字典）"""
    if not isinstance(alt_text, str) or not PAGE_MARKER_RE.search(alt_text):
        return {}
    result: Dict[int, int] = {}
    for start, end, page_no in _segments(alt_text):
        result[page_no] = _visible_length(PAGE_MARKER_RE.sub("", alt_text[start:end]))
    return result


def page_quality_report(
    text: str,
    alt_texts: Optional[List[str]] = None,
    slots: Optional[List[Dict[str, Any]]] = None,
    fill_count: int = 0,
    unverified_slots: Optional[List[Dict[str, Any]]] = None,
    table_pages: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """按页汇总抽取质量，输出可疑页清单与概要

    可疑信号只取「结构类」证据（空页、单字成行、数字单位断行、括号不配平、第二通道更完整），
    刻意不把「有空槽」本身当可疑证据，否则真漏填会被自己的空槽无限降级。
    例外：unverified_slots 传入「已确认无法核对的空槽」时，其所在页标记 unverified_slot ——
    这类页是「文字层只抽到一部分」的典型形态（无任何结构信号），必须单独暴露出来。
    table_pages 为多列表格页（按 PDF 文字坐标识别），这类页文本层按视觉行拼接，
    「文字错位/排版错位」类结论大多为抽取伪影，标记后由审核侧降级待确认。
    """
    if not isinstance(text, str) or not text.strip():
        return {
            "page_count": 0,
            "pages": [],
            "suspect_pages": [],
            "text_order_pages": [],
            "empty_slot_count": 0,
            "empty_slot_pages": [],
            "fill_count": fill_count,
            "table_pages": [],
            "summary": "",
        }
    table_page_set: set = set()
    for entry in table_pages or []:
        try:
            table_page_set.add(int(entry))
        except (TypeError, ValueError):
            continue
    slot_list: List[Dict[str, Any]] = slots if isinstance(slots, list) else find_empty_slots(text)
    stats: List[Dict[str, Any]] = _page_stats(text)
    alt_channels: List[str] = [item for item in (alt_texts or []) if isinstance(item, str) and item.strip()]
    alt_by_page: Dict[int, int] = {}
    for alt in alt_channels:
        for page_no, chars in _alt_page_chars(alt).items():
            alt_by_page[page_no] = max(alt_by_page.get(page_no, 0), chars)
    slot_pages: List[int] = []
    for slot in slot_list:
        page_no = int(slot.get("page", 0) or 0)
        if page_no not in slot_pages:
            slot_pages.append(page_no)
    unverified_by_page: Dict[int, int] = {}
    for slot in unverified_slots or []:
        page_no = int(slot.get("page", 0) or 0)
        unverified_by_page[page_no] = unverified_by_page.get(page_no, 0) + 1
    suspect_pages: List[int] = []
    order_suspect_pages: List[int] = []
    pages_meta: List[Dict[str, Any]] = []
    for stat in stats:
        flags: List[str] = []
        if int(stat["chars"]) < EMPTY_PAGE_CHARS:
            flags.append("empty_page")
        if int(stat["page"]) in unverified_by_page:
            flags.append("unverified_slot")
        if int(stat["single_char_lines"]) >= SINGLE_CHAR_LINES_LIMIT:
            flags.append("single_char_lines")
        if int(stat["numeric_unit_break"]) >= NUM_UNIT_BREAK_LIMIT:
            flags.append("numeric_unit_break")
        if int(stat["open_brackets"]) != int(stat["close_brackets"]):
            flags.append("bracket_imbalance")
        alt_chars: int = alt_by_page.get(int(stat["page"]), 0)
        if alt_chars > max(int(stat["chars"]), 1) * ALT_RICHER_RATIO:
            flags.append("alt_channel_richer")
        # 文本顺序错乱：同页既有「孤标签行」又有「孤立值行」→ 标签与取值在文本层被拆开
        if int(stat.get("lone_labels", 0) or 0) >= 1 and int(stat.get("orphan_values", 0) or 0) >= 1:
            flags.append("text_order_suspect")
            order_suspect_pages.append(int(stat["page"]))
        # 多列表格页：文本层按视觉行拼接，单元格内换行/列间文字会被压到同一行
        if int(stat["page"]) in table_page_set:
            flags.append(TABLE_LAYOUT_FLAG)
        if flags:
            page_no = int(stat["page"])
            if page_no not in suspect_pages:
                suspect_pages.append(page_no)
        pages_meta.append({**stat, "flags": flags})
    summary_parts: List[str] = []
    if suspect_pages:
        summary_parts.append(f"可疑页 {len(suspect_pages)} 页")
    if order_suspect_pages:
        summary_parts.append(f"文本顺序异常 {len(order_suspect_pages)} 页")
    if slot_list:
        summary_parts.append(f"空槽 {len(slot_list)} 处（已回填 {fill_count} 处）")
    unverified_count: int = sum(unverified_by_page.values())
    if unverified_count:
        summary_parts.append(f"待核实空槽 {unverified_count} 处")
    return {
        "page_count": len(pages_meta),
        "pages": pages_meta,
        "suspect_pages": sorted(suspect_pages),
        "text_order_pages": sorted(order_suspect_pages),
        "empty_slot_count": len(slot_list),
        "empty_slot_pages": sorted(slot_pages),
        "unverified_slot_count": unverified_count,
        "unverified_slot_pages": sorted(unverified_by_page),
        "bracket_imbalance_pages": bracket_imbalance_pages(text),
        "alt_channel_count": len(alt_channels),
        "fill_count": fill_count,
        "table_pages": sorted(table_page_set),
        "summary": "；".join(summary_parts),
    }


# 括号对（内容非空才算有效证据）
_BRACKET_PAIR_RE = re.compile(r"[（(]([^（）()\n]{1,40})[）)]")
# 回填锚点：空槽前紧邻的字符（去空白），要求与第二通道同位置一致
ANCHOR_LEN = 6


def _anchor_of(slot: Dict[str, Any]) -> str:
    """取空槽回填锚点（空槽前紧邻 ANCHOR_LEN 个字符）"""
    context: str = str(slot.get("context", "") or "")
    return context[-ANCHOR_LEN:] if context else ""


def _fill_from_bracket_channel(
    slot: Dict[str, Any],
    alt_texts: List[str],
) -> Tuple[str, str]:
    """在第二通道里按「同锚点 + 同引导词」找到非空括号，返回 (括号内正文, 通道说明)"""
    anchor: str = _anchor_of(slot)
    hint: str = str(slot.get("hint", "") or "")
    if not anchor:
        return "", ""
    for index, alt in enumerate(alt_texts, start=1):
        for matched in _BRACKET_PAIR_RE.finditer(alt):
            inner: str = matched.group(1).strip()
            if not inner:
                continue
            # 引导词必须一致（“（含 ）”只能补成“（含 XXX）”，不能补成“（共 XXX）”）
            if hint:
                if not inner.startswith(hint):
                    continue
                content: str = inner[len(hint):].strip()
            else:
                content = inner
            if not content:
                continue
            before: str = re.sub(r"\s+", "", alt[max(0, matched.start() - 32):matched.start()])
            if anchor not in before:
                continue
            return content, f"第二通道#{index}"
    return "", ""


def verify_and_fill_empty_slots(
    text: str,
    alt_texts: Optional[List[str]] = None,
    slots: Optional[List[Dict[str, Any]]] = None,
    page_verifier: Optional[Callable[[int, str, str], str]] = None,
) -> Dict[str, Any]:
    """核对空槽并回填，返回 {text, fixes, unresolved, fill_count}

    核对顺序：第二通道（docx 全结构文本 / 另一引擎文本）→ `page_verifier`（页图定向核对）。
    只回填「括号型空槽」，且要求同锚点、同引导词双重一致；核对不到的原样保留，
    由审核侧按抽取质量降级为待确认，绝不猜内容。
    """
    if not isinstance(text, str) or not text.strip():
        return {"text": text if isinstance(text, str) else "", "fixes": [], "unresolved": [], "fill_count": 0}
    slot_list: List[Dict[str, Any]] = slots if isinstance(slots, list) else find_empty_slots(text)
    channels: List[str] = [item for item in (alt_texts or []) if isinstance(item, str) and item.strip()]
    fixes: List[Dict[str, Any]] = []
    unresolved: List[Dict[str, Any]] = []
    if not slot_list:
        return {"text": text, "fixes": [], "unresolved": [], "fill_count": 0}
    if not channels and page_verifier is None:
        return {"text": text, "fixes": [], "unresolved": slot_list, "fill_count": 0}

    verifier_cache: Dict[Tuple[int, str, str], str] = {}
    pieces: List[str] = []
    cursor: int = 0
    for slot in slot_list:
        start: int = int(slot.get("start", 0) or 0)
        end: int = int(slot.get("end", 0) or 0)
        if start < cursor or end <= start or end > len(text):
            unresolved.append(slot)
            continue
        matched_text: str = text[start:end]
        hint: str = str(slot.get("hint", "") or "")
        # 只回填括号型空槽，量值空位（“约 。”）无原位可填，交审核侧降级复核
        if matched_text.lstrip()[:1] not in ("（", "(", "【", "["):
            unresolved.append(slot)
            continue
        inner, source = _fill_from_bracket_channel(slot, channels)
        if not inner and page_verifier is not None:
            inner, source = _fill_from_page_image(slot, page_verifier, verifier_cache)
        if not inner:
            unresolved.append(slot)
            continue
        replaced: str = f"（{hint}{inner}）"
        pieces.append(text[cursor:start])
        pieces.append(replaced)
        cursor = end
        fixes.append(
            {
                "page": slot.get("page", 0),
                "before": matched_text,
                "after": replaced,
                "inner": inner,
                "label": slot.get("label", ""),
                "line": slot.get("line", ""),
                "source": source,
            }
        )
    pieces.append(text[cursor:])
    repaired: str = "".join(pieces)
    if fixes or unresolved:
        logger.info("空槽二次核实：回填 %d 处，未核实 %d 处", len(fixes), len(unresolved))
    return {"text": repaired, "fixes": fixes, "unresolved": unresolved, "fill_count": len(fixes)}


def _fill_from_page_image(
    slot: Dict[str, Any],
    page_verifier: Callable[[int, str, str], str],
    cache: Dict[Tuple[int, str, str], str],
) -> Tuple[str, str]:
    """用页图定向核对兜底：把该页图像交给视觉通道，只问这一处括号里写了什么"""
    page_no = int(slot.get("page", 0) or 0)
    anchor: str = _anchor_of(slot)
    hint: str = str(slot.get("hint", "") or "")
    if page_no <= 0 or not anchor:
        return "", ""
    key: Tuple[int, str, str] = (page_no, anchor, hint)
    if key in cache:
        inner = cache[key]
    else:
        try:
            raw = page_verifier(page_no, anchor, hint)
        except Exception as e:  # noqa: BLE001
            logger.warning("空槽页图核对失败：第%s页 %s", page_no, e)
            raw = ""
        inner = _clean_verifier_inner(str(raw or ""), hint)
        cache[key] = inner
    if not inner:
        return "", ""
    return inner, f"页图核对#第{page_no}页"


_SLOT_INNER_STOPWORDS: Tuple[str, ...] = (
    "没有",
    "未见",
    "无文字",
    "无法",
    "不能",
    "未填",
    "不知道",
    "不确定",
    "抱歉",
    "请",
    "该页",
    "核对",
    "确认",
    "看不清",
    "模糊",
    "图片",
)
_SLOT_INNER_PUNCT: Tuple[str, ...] = ("，", "。", "；", "？", "！", "：", "、", ",", ".", ";", "?", "!")
SLOT_INNER_MAX_LEN = 20


def _clean_verifier_inner(raw: str, hint: str) -> str:
    """校验视觉通道返回的括号内容：去空白/去括号/限长，明显不合理一律丢弃

    视觉模型可能用自然语言回答（如“该页括号内没有看到文字，请人工核对”），
    这类句子一旦被当成括号内容回填，会制造比空槽更难发现的数据错误，因此统一丢弃。
    """
    inner: str = re.sub(r"\s+", "", raw)
    inner = inner.strip("（）()【】[]:：")
    if hint and inner.startswith(hint):
        inner = inner[len(hint):].strip()
    if not inner or len(inner) > SLOT_INNER_MAX_LEN:
        return ""
    if any(word in inner for word in _SLOT_INNER_STOPWORDS):
        return ""
    if any(mark in inner for mark in _SLOT_INNER_PUNCT):
        return ""
    if inner in ("无", "无内容", "空", "未填写", "N/A", "null", "None"):
        return ""
    return inner

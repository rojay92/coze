"""字段级锚点检索（Anchor Retrieval）

长文档里真正参与「字段级审核」的内容只占很小一部分（编号、日期、标准、仪器、结论、样品），
把整篇压成头尾截断既费 token 又漏信息。本模块按关键词/格式锚点定位到具体行，
只截取命中行及其上下文窗口，把 25~38 万字的报告压缩到几千字，供字段级节点使用。
"""
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

# 锚点输出总长上限（字符）
MAX_ANCHOR_CHARS = 9000
# 命中行前后保留的行数
WINDOW_BEFORE = 1
WINDOW_AFTER = 2
# 锚点文本少于该长度时视为失效，调用方应回退整篇截断
MIN_ANCHOR_CHARS = 200

# 锚点规则：(类别, 正则)
_ANCHOR_RULES: Tuple[Tuple[str, str], ...] = (
    # 编号锚点：同时兼容「…编号」与「…单号」（报告里任务单号/委托单号/样品单号常以“单号”出现，
    # 只认“编号”会把整行漏在锚点窗口之外，模型根本看不到该字段）
    ("number", r"(报告|委托|任务|样品|合同|项目|工程|检测)\s*(?:编\s*号|单\s*号)|编\s*号\s*[:：]|\bNo\.?\s*[:：]"),
    # 样品锚点：兼容「样 品 编 号」这类 OCR/排版插入空白的表头，并覆盖试块、等级/规格等常见同义标签
    ("sample", r"(?:样|试)\s*品\s*(?:编\s*号|名\s*称|状\s*态|来\s*源|数\s*量|规\s*格|等\s*级)|试\s*块|(?:点位|测点)\s*(?:编号|名称|状态)"),
    ("date", r"(收样|采样|检测|试验|签发|报告|成型|委托|送样|完成|出具)\s*日\s*期|日\s*期\s*[:：]|\d{4}\s*[年\-/]\s*\d{1,2}\s*[月\-/]\s*\d{1,2}"),
    ("standard", r"(GB|HJ|DB|JJG|ISO|CJ|SL|NY|SN|WS|CECS|T/)\s*/?\s*[A-Z]{0,3}\s*\d{2,}"),
    ("instrument", r"(仪器|设备|装置)\s*(名称|编号|型号|规格)|型\s*号\s*[:：]|(检定|校准)\s*(证书|日期|结果)|(仪器|设备)\s*(投入|配备|清单)|唯一性\s*(编\s*号|编\s*码)|主\s*(?:要|检)\s*仪\s*器\s*设\s*备|(?:仪器|设备)\s*清\s*单"),
    # 仪器清单行锚点：段落式清单「电热鼓风恒温干燥箱（ZDJC-4579）、…」既不是表格也不是键值行，
    # 标题若写成「主检仪器设备」等变体就整段进不了片段，靠「名称（编号）」形态兜底把清单行捞进片段
    ("equipment_row", r"[（(]\s*[A-Za-z]{2,8}\s*[-\u2010-\u2015]\s*[A-Za-z0-9]{1,8}\s*[)）]"),
    # 仪器设备表锚点：命中后按「整页扩窗」，避免多列表格把表头与数据行拆到锚点窗口之外
    ("equipment_table", r"(?:仪器|设备)[^\n]{0,6}(?:投入|配备)[^\n]{0,4}表|(?:仪器|设备)\s*清\s*单|^\s*(?:[（(]?\s*[一二三四五六七八九十]+\s*[）)、.．]\s*)?探\s*测\s*设\s*备\s*$|表\s*\d+\s*[-－—.．]\s*\d+[^\n]{0,12}(?:仪器|设备)|唯一性\s*(?:编\s*号|编\s*码)"),
    ("conclusion", r"(检测|检验|评价|判定)\s*结\s*论|判\s*定\s*(依据|结果)|是否\s*合格|符\s*合\s*(要求|标准)"),
    # 检测对象锚点：检测参数/检测内容/检测项目常以表格列名或「检测项目：」形式出现在正文中段，
    # 此前没有该锚点，长报告会把整张检测项目表挤出片段，导致参数抽取为空
    (
        "detect_object",
        r"(?:^|[\s|])(?:检\s*测|检\s*验|试\s*验|测\s*试|鉴\s*定|排\s*查)\s*(?:项\s*目|参\s*数|内\s*容)\s*(?:名\s*称)?\s*(?:[:：]|$|[\s|])",
    ),
    ("person", r"(批准|审核|编制|签发|检测|主检)\s*(人|员|者)|授\s*权\s*签\s*字"),
)
_RULES_COMPILED: Tuple[Tuple[str, "re.Pattern[str]"], ...] = tuple(
    (name, re.compile(pattern)) for name, pattern in _ANCHOR_RULES
)
# 命中后需要「整页扩窗」的锚点类别：多列仪器设备表按单元格线性化，±N 行窗口装不下一条记录
_EXPAND_PAGE_KINDS = frozenset({"equipment_table"})

# 「标签 + 空白 + 值」与「a | b | c」这类表格行：表格里的字段行通常没有冒号，
# 只有加这条规则才能在去重后仍把各页的字段行带进片段（否则表格字段整段丢失）
_KV_LINE_RE = re.compile(
    r"(?:^[ \t]*[\u4e00-\u9fa5]{2,12}[ \t]{2,}[^\s].{0,60}$)|(?:[^\s|]\s*\|\s*[^\s|])"
)


# 重复行（页眉/页脚/水印）判定：同一行内容出现 ≥ 该次数即视为版式噪声，只保留首次出现
REPEAT_LINE_MIN = 3
_MIN_REPEAT_LEN = 6
# 页标记（PDF 按页抽取 / 扫描件逐页 OCR 写入）
_PAGE_MARKER_RE = re.compile(r"【第(\d+)页】")
# 头/尾截断向页边界对齐的容差：切点附近有页标记时，扩到页边界，避免把某一页的标签与值切开
_PAGE_ALIGN_WINDOW = 600


def _normalize_line_key(line: str) -> str:
    """重复行判定用的归一键：去掉全部空白"""
    return re.sub(r"\s+", "", line or "")


def _demote_repeated_lines(lines: List[str]) -> Tuple[List[str], int]:
    """重复出现的页眉/页脚/水印行只保留首次出现，返回 (处理后的行, 去掉的行数)

    页眉里的「报告编号」在长报告里会重复上百次：既占满锚点预算把真正的字段行挤掉，
    又给模型制造「同一字段多个值」的歧义。
    """
    counts: Dict[str, int] = {}
    for line in lines:
        key: str = _normalize_line_key(line)
        if len(key) < _MIN_REPEAT_LEN or _PAGE_MARKER_RE.search(line or ""):
            continue
        counts[key] = counts.get(key, 0) + 1
    repeated: set = {key for key, count in counts.items() if count >= REPEAT_LINE_MIN}
    if not repeated:
        return lines, 0
    seen: set = set()
    result: List[str] = []
    dropped: int = 0
    for line in lines:
        key = _normalize_line_key(line)
        if key in repeated:
            if key in seen:
                dropped += 1
                continue
            seen.add(key)
        result.append(line)
    return result, dropped


def _line_page_numbers(lines: List[str]) -> List[int]:
    """为每一行标注所属页码（无页标记文档记 0），用于锚点预算按页分配"""
    pages: List[int] = []
    current: int = 0
    for line in lines:
        matched = _PAGE_MARKER_RE.search(line or "")
        if matched:
            try:
                current = int(matched.group(1))
            except (TypeError, ValueError):
                current = current
        pages.append(current)
    return pages


def _align_head_to_page(text: str, position: int, window: int = _PAGE_ALIGN_WINDOW) -> int:
    """把头部切点对齐到下一页起始：切点后不远处有页标记时，扩到该页标记处"""
    next_marker: int = text.find("【第", position)
    if 0 <= next_marker <= position + window:
        return next_marker
    return position


def _safe_head(text: str, limit: int) -> str:
    """按行/页边界安全截断头部，绝不把一行或一页的标签与值切开"""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut: int = text.rfind("\n", 0, limit)
    if cut <= 0:
        cut = limit
    cut = _align_head_to_page(text, cut)
    return text[:cut]


def _safe_tail(text: str, limit: int) -> str:
    """按行/页边界安全截断尾部，起始点尽量落在某页起始处"""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    start: int = text.find("\n", max(0, len(text) - limit))
    start = max(0, len(text) - limit) if start < 0 else start + 1
    prev_marker: int = text.rfind("【第", 0, start)
    if 0 <= prev_marker and start - prev_marker <= _PAGE_ALIGN_WINDOW:
        start = prev_marker
    return text[start:]


def _round_robin_by_page(
    blocks: List[Tuple[int, int, str]], max_chars: int
) -> List[Tuple[int, int, str]]:
    """超预算时按页轮转取块：每页轮流取一块，保证后段页码也有代表，

    而不是像原来那样遇到预算上限就 break（只有前几页被保留，后面的字段全部丢失）。
    """
    groups: Dict[int, List[Tuple[int, int, str]]] = {}
    order: List[int] = []
    for item in blocks:
        page_no: int = item[1]
        if page_no not in groups:
            groups[page_no] = []
            order.append(page_no)
        groups[page_no].append(item)
    chosen: List[Tuple[int, int, str]] = []
    total: int = 0
    round_index: int = 0
    while True:
        progressed: bool = False
        for page_no in order:
            bucket: List[Tuple[int, int, str]] = groups[page_no]
            if round_index >= len(bucket):
                continue
            progressed = True
            item: Tuple[int, int, str] = bucket[round_index]
            cost: int = len(item[2]) + 1
            if total + cost > max_chars:
                continue
            chosen.append(item)
            total += cost
        if not progressed:
            break
        round_index += 1
    chosen.sort(key=lambda item: item[0])
    return chosen


def _page_line_ranges(line_pages: List[int]) -> Dict[int, List[int]]:
    """页码 → 行号列表（保持文本顺序），用于「整页扩窗」"""
    ranges: Dict[int, List[int]] = {}
    for index, page_no in enumerate(line_pages):
        ranges.setdefault(page_no, []).append(index)
    return ranges


# 新章节标题（一、二、… / 1. / （1））：出现时说明跨页表格已经结束，不再向下扩页
_SECTION_HEAD_RE = re.compile(r"^\s*[（(]?\s*(?:[一二三四五六七八九十]+|\d{1,2})\s*[）)、.．]")


def _page_continues_table(lines: List[str], start: int, end: int) -> bool:
    """下一页是否仍是同一张表（表头复现/仍有设备行），用于表格跨页时补上续页"""
    if start >= end:
        return False
    first_line: str = ""
    for index in range(start, end):
        text: str = lines[index].strip()
        if text:
            first_line = text
            break
    if first_line and _SECTION_HEAD_RE.match(first_line):
        return False
    joined: str = "\n".join(lines[start:end])
    return bool(re.search(r"唯一性\s*(?:编\s*号|编\s*码)|ZDJC|仪器|设备|型号", joined))


def build_anchor_text(
    text: str,
    kinds: Optional[Iterable[str]] = None,
    max_chars: int = MAX_ANCHOR_CHARS,
    dedupe: bool = True,
    include_kv: bool = False,
) -> str:
    """按锚点截取关键行窗口，返回带行号标记的片段文本；无命中返回空串

    - `dedupe=True` 先去掉重复出现的页眉/页脚/水印行（同一行出现 ≥ REPEAT_LINE_MIN 次只保留首次），
      否则「报告编号」这类页眉会占满预算，把真正的字段行挤出片段；
    - `include_kv=True` 额外把「标签 + 空白 + 值」/「a | b | c」这类表格字段行纳入锚点，
      表格字段行通常不带冒号，只靠关键词锚点会整段漏掉；
    - 仪器设备表锚点命中后按**整页**扩窗（并补跨页续页），避免多列表格把表头与数据行拆散；
      超预算时优先保留表格页，再按页轮转分配剩余预算。
    """
    if not text:
        return ""
    kinds_set: Optional[set] = set(kinds) if kinds is not None else None

    lines: List[str] = text.splitlines()
    if dedupe:
        lines, _dropped = _demote_repeated_lines(lines)
    line_pages: List[int] = _line_page_numbers(lines)

    hit_kinds: Dict[int, List[str]] = {}
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        if include_kv and kinds_set is None and _KV_LINE_RE.search(line):
            hit_kinds.setdefault(index, []).append("kv")
        for name, pattern in _RULES_COMPILED:
            if kinds_set is not None and name not in kinds_set:
                continue
            if pattern.search(line):
                hit_kinds.setdefault(index, []).append(name)

    if not hit_kinds:
        return ""

    # 命中行向上下扩展窗口，相邻窗口自然合并（用行号集合去重）
    selected: set = set()
    priority_positions: set = set()
    for index in hit_kinds:
        for offset in range(-WINDOW_BEFORE, WINDOW_AFTER + 1):
            position = index + offset
            if 0 <= position < len(lines):
                selected.add(position)

    # 仪器设备表：命中即扩到整页（表格页的单元格会被线性化成独立行，±2 行窗口装不下一条记录）
    expand_pages: set = set()
    for index, names in hit_kinds.items():
        if not _EXPAND_PAGE_KINDS.intersection(names):
            continue
        page_no: int = line_pages[index]
        if page_no <= 0:
            continue
        expand_pages.add(page_no)
    if expand_pages:
        ranges: Dict[int, List[int]] = _page_line_ranges(line_pages)
        for page_no in sorted(expand_pages):
            for position in ranges.get(page_no, []):
                selected.add(position)
                priority_positions.add(position)
            next_positions: List[int] = ranges.get(page_no + 1, [])
            if next_positions and _page_continues_table(
                lines, next_positions[0], next_positions[-1] + 1
            ):
                for position in next_positions:
                    selected.add(position)
                    priority_positions.add(position)

    blocks: List[Tuple[int, int, str]] = []
    for position in sorted(selected):
        line: str = lines[position].strip()
        if not line:
            continue
        tags: List[str] = sorted(set(hit_kinds.get(position, [])))
        tag_text: str = "/".join(tags) if tags else "上下文"
        blocks.append((position, line_pages[position], f"【{tag_text}】L{position + 1}: {line}"))

    if not blocks:
        return ""
    total_chars: int = sum(len(block) + 1 for _, _, block in blocks)
    if total_chars > max_chars:
        priority_blocks: List[Tuple[int, int, str]] = [
            block for block in blocks if block[0] in priority_positions
        ]
        other_blocks: List[Tuple[int, int, str]] = [
            block for block in blocks if block[0] not in priority_positions
        ]
        if priority_blocks:
            kept: List[Tuple[int, int, str]] = _round_robin_by_page(
                priority_blocks, max(1, int(max_chars * 0.6))
            )
            used: int = sum(len(block) + 1 for _, _, block in kept)
            kept += _round_robin_by_page(other_blocks, max_chars - used)
            kept.sort(key=lambda item: item[0])
            blocks = kept
        else:
            blocks = _round_robin_by_page(blocks, max_chars)
    return "\n".join(block for _, _, block in blocks)



def anchor_stats(text: str, anchor_text: str) -> Dict[str, Any]:
    """锚点压缩效果统计，用于日志与覆盖度透出"""
    total: int = len(text or "")
    kept: int = len(anchor_text or "")
    saved: int = max(0, total - kept)
    return {
        "mode": "anchor",
        "total_chars": total,
        "anchor_chars": kept,
        "saved_chars": saved,
        "save_ratio": round(saved / total, 4) if total else 0.0,
    }


def cover_excerpt(text: str, head_chars: int = 2500, max_chars: int = 4500) -> str:
    """封面片段：文档开头 + 编号/日期锚点窗口，供封面比对使用（不送整篇）"""
    if not text:
        return ""
    head: str = _safe_head(text, head_chars)
    anchor: str = build_anchor_text(text, kinds=("number", "date", "sample"), max_chars=max_chars - len(head))
    if not anchor:
        return head
    return f"{head}\n\n===== 关键字段锚点窗口 =====\n{anchor}"


def field_level_excerpt(
    text: str,
    head_chars: int = 5000,
    tail_chars: int = 1500,
    anchor_chars: int = 12000,
) -> str:
    """字段级抽取用片段：文档开头（封面/目录/依据）+ 锚点窗口 + 结尾（结论/签署）

    解决整篇截断「只留头尾、丢掉中间字段」的问题，同时把输入压到万字符级。
    三处都按**行/页边界**截断，并先剔除重复页眉页脚，避免「标签在片段尾、值在片段外」
    这种跨片段错配（字段坐标错乱的直接来源）。
    """
    if not text:
        return ""
    lines: List[str] = text.splitlines()
    deduped_lines, _dropped = _demote_repeated_lines(lines)
    deduped: str = "\n".join(deduped_lines)
    head: str = _safe_head(deduped, head_chars)
    tail: str = _safe_tail(deduped, tail_chars) if len(deduped) > tail_chars else ""
    # 锚点只在中段检索：头/尾已包含的内容不再重复送，避免同一字段在一次输入里出现多次
    middle_end: int = len(deduped) - len(tail) if tail else len(deduped)
    middle: str = deduped[len(head):middle_end] if middle_end > len(head) else ""
    anchor: str = build_anchor_text(middle, max_chars=anchor_chars, dedupe=False, include_kv=True)
    parts: List[str] = [part for part in (head, anchor, tail) if part]
    return "\n\n===== 分段 =====\n".join(parts)


# 字段值出现窗口：上下文前后字符数
VALUE_WINDOW_CHARS = 160
# 字段值出现窗口输出的总长上限（字符）
VALUE_EXCERPT_MAX_CHARS = 16000
# 参与出现窗口检索的字段值最短长度（过短的值会命中大量噪声）
VALUE_MIN_LEN = 3
# 单次参与检索的字段值数量上限
VALUE_MAX_COUNT = 60
# 整行扩展的长度闸门：单行超过该字符数时不做整行扩展（避免把整篇挤进一个窗口）
LINE_EXPAND_MAX_CHARS = 600


def _expand_span_to_lines(text: str, begin: int, end: int) -> Tuple[int, int]:
    """把上下文窗口对齐到整行边界（行首 → 行尾）

    表格类文本里「标签 + 值」常被换行/单元格分隔符拆开，若窗口从行中间切入，
    模型会看到光秃秃的数值而看不到所属行标签，进而把相邻两行的值当成同一字段。
    因此窗口向前回退到行首、向后延伸到行尾；单行过长时保持原窗口（成本闸门）。
    """
    line_begin: int = text.rfind("\n", 0, begin) + 1
    line_end: int = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    if line_end - line_begin > LINE_EXPAND_MAX_CHARS:
        return begin, end
    # 含行尾换行符，保证片段里保留行边界
    return line_begin, min(len(text), line_end + 1)


def value_occurrence_excerpt(
    text: str,
    values: Iterable[Any],
    window: int = VALUE_WINDOW_CHARS,
    max_chars: int = VALUE_EXCERPT_MAX_CHARS,
    min_value_len: int = VALUE_MIN_LEN,
) -> str:
    """按「字段值在全文的所有出现位置」截取上下文窗口

    一致性类审核（同一字段在不同位置取值是否一致）只需要看到每个已抽取取值的
    全部出现位置及其上下文，不需要整篇正文。本函数把这些窗口拼成片段，
    相较整篇可压缩 80% 以上，且不丢失任何「取值冲突点」。

    无任何命中时返回空串，由调用方决定回退策略。
    """
    if not isinstance(text, str) or not text:
        return ""

    collected: List[str] = []
    seen_values: Set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            continue
        value: str = raw.strip()
        if len(value) < min_value_len or value in seen_values:
            continue
        seen_values.add(value)
        collected.append(value)
        if len(collected) >= VALUE_MAX_COUNT:
            break
    if not collected:
        return ""

    spans: List[Tuple[int, int]] = []
    for value in collected:
        start: int = 0
        while True:
            pos: int = text.find(value, start)
            if pos < 0:
                break
            begin: int = max(0, pos - window)
            end: int = min(len(text), pos + len(value) + window)
            spans.append(_expand_span_to_lines(text, begin, end))
            start = pos + len(value)
    if not spans:
        return ""

    spans.sort()
    merged: List[List[int]] = []
    for begin, end in spans:
        if merged and begin <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append([begin, end])

    parts: List[str] = []
    used: int = 0
    for begin, end in merged:
        piece: str = text[begin:end].strip()
        if not piece:
            continue
        remain: int = max_chars - used
        if remain <= 200:
            break
        if len(piece) > remain:
            piece = piece[:remain]
        start_line: int = text.count("\n", 0, begin) + 1
        end_line: int = text.count("\n", 0, end) + 1
        parts.append(f"[行 {start_line}-{end_line}] [@{begin}]\n{piece}")
        used += len(piece)
    if not parts:
        return ""
    return (
        "===== 字段值出现窗口（同一字段取值是否一致请比对这些位置） =====\n"
        "说明：窗口按整行截取，同一行内多个单元格以换行或竖线分隔；"
        "标注了[行 N]的是原文行号。不同行的取值分属不同单元格/检测项目，"
        "即使数值同形或仅比较符不同，也不得视为同一字段的两处取值。\n"
        + "\n\n".join(parts)
    )

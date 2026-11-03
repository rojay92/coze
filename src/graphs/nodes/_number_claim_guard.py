"""数字类审核断言的统一守卫

【为什么需要这一层】
模型经常从「按视觉行拼接的文本层」里对编号/序号做数值判断（跳号、缺号、位数写错、重号）。
但多列/多段表格页的文本层会丢失列边界，并排两列的编号被压成相邻 token，
于是产生大量伪影结论：「85 跳至 186」「缺第 6 号」「1199 写成 199」。
这些结论的共同特征是——**模型把「文本相邻」当成了「序列相邻」**。

【治理思路】
所有数字类结论走同一入口，三步走：
  1) 断言提取：这次到底在说哪些编号（区间端点 / 点名缺失值 / 被质疑值与推断值）
  2) 证据复核：这些编号在原文里是否真的作为「表格单元格编号」存在、区间覆盖率多少
  3) 结论放行：只放行能证实的；纯推断的一律丢弃

【扩展方式】
新增一类数字误报，只需在 `_DETECTORS` 注册一条检测器、在 `_VERDICTS` 注册一条裁决策略，
不需要改动主流程和其他策略。
"""

import logging
import re
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

logger = logging.getLogger(__name__)

# 页标记：与 format_audit 的切页规则保持一致（本模块独立定义，避免反向依赖造成循环导入）
_PAGE_MARKER_RE = re.compile(r"【第(\d+)页】")

# 条目被判为「已核实为真实问题」的标记：后续降级逻辑遇到该标记必须放行，
# 否则真判出来的问题又会被降级成「待确认」，等于白判。
SEQUENCE_VERIFIED_KEY = "_sequenceVerified"

# 编号类字段/类型的关键词
SEQUENCE_TARGETS: Tuple[str, ...] = ("序号", "编号", "条目号", "缺陷号")

# 指向「表格/调查表/记录表内的编号」的上下文词：
# 模型常把表内序号误标成「章节序号异常」，此时以 summary 的实际对象为准，不按章节豁免
TABLE_CONTEXT_RE = re.compile(
    r"(?:表|清单|记录)(?:中|内|里)?的?(?:序号|编号)|表内|表中|调查表|记录表|缺陷编号|缺陷记录"
)

# 区间覆盖率阈值：区间内编号在原文出现比例高于该值 → 判定为「顺序被打乱」而非缺失
COVERAGE_RATIO = 0.3


class NumberClaim(NamedTuple):
    """一条数字类断言"""

    kind: str
    numbers: List[int]


ClaimDetector = Callable[[Dict[str, Any]], Optional[NumberClaim]]
ClaimVerdict = Callable[[NumberClaim, str], Optional[str]]


# ---------------------------------------------------------------------------
# 证据工具
# ---------------------------------------------------------------------------


def page_scope_text(text: str, refs: List[int]) -> str:
    """按「【第N页】」取出引用页及其相邻页正文（无页标记时返回全文）"""
    if not text:
        return ""
    parts: List[str] = _PAGE_MARKER_RE.split(text)
    if len(parts) < 3:
        return text
    wanted: set = set()
    for ref in refs:
        wanted.update((ref - 1, ref, ref + 1))
    collected: List[str] = []
    for idx in range(1, len(parts) - 1, 2):
        try:
            page = int(parts[idx])
        except (TypeError, ValueError):
            continue
        if page in wanted:
            collected.append(parts[idx + 1])
    return "\n".join(collected) if collected else text


def cell_number_present(scope_text: str, value: int) -> bool:
    """编号是否作为「表格行首/单元格编号」出现（而非仅作为正文里的某个数值）

    单/两位数在正文里到处都是，若用「全文是否出现」判定，会把真实缺号误判成伪影。
    因此要求它出现在行首或单元格分隔符之后，才认作该编号确实存在。
    """
    if not scope_text:
        return False
    pattern = re.compile(
        r"(?:^|[\n|｜\t、])\s*" + str(value) + r"\s*(?=[\s、.．，,)）\]】|｜\t]|$)", re.MULTILINE
    )
    return bool(pattern.search(scope_text))


def _number_token_present(scope_text: str, value: int) -> bool:
    """编号是否在正文里以独立数字出现（不要求单元格边界）

    用途：分片模型「看不到」某个编号就断言缺号，但该编号可能落在相邻页、
    或被行拼接挤进了别的 token。这里按独立数字再兜一次，避免跨页误报。
    排除「第 N 页」「表 N-M」「图 N」这类标号引用，防止页码/表号冒充表格编号。
    """
    if not scope_text:
        return False
    pattern = re.compile(r"(?<!\d)" + str(value) + r"(?!\d)")
    for match in pattern.finditer(scope_text):
        prefix: str = scope_text[max(0, match.start() - 2) : match.start()]
        suffix: str = scope_text[match.end() : match.end() + 2]
        if "第" in prefix or "表" in prefix or "图" in prefix:
            continue
        if "页" in suffix:
            continue
        if suffix.startswith("-") or suffix.startswith("－") or suffix.startswith("—"):
            continue
        return True
    return False


_JOINED_TOKEN_RE = re.compile(r"(?<!\d)\d{3,6}(?!\d)")


def _joined_number_present(scope_text: str, value: int) -> bool:
    """编号被相邻单元格压成拼接数字时（1|28 → 128、8|6 → 86）按前后缀拆分识别

    只对两位及以上编号启用：单位编号（5、6）在「15」「56」这类数字里太容易误命中，
    宁可保留人工复核，也不把真实缺号放掉。
    """
    if not scope_text or value < 10:
        return False
    target: str = str(value)
    for token in _JOINED_TOKEN_RE.findall(scope_text):
        if token == target:
            continue
        extra_int: int = len(token) - len(target)
        if not 1 <= extra_int <= 2:
            continue
        if token.endswith(target) or token.startswith(target):
            return True
    return False


_SEQUENCE_ROW_TEMPLATE = r"(?m)^[ \t\u3000]*(?:第\s*)?0*{}\s*(?:[|｜、,，.．:：]|[ \t\u3000]{{2,}}|\t|$)"

_CROSS_PAGE_SEQUENCE_HINTS: Tuple[str, ...] = (
    "跨页",
    "续表",
    "续页",
    "分页",
    "表格空白",
    "无对应序号",
    "无序号内容",
    "序号内容在另",
)


def _sequence_row_present(full_text: str, value: int) -> bool:
    """全文范围取证：该编号是否以「序号行」形态出现（行首编号 + 分隔符/多空格/行尾）

    跨页续排的表格，序号只出现在续页的首行或上一页末行，条目点名页里看不到，
    因此不能只在条目涉及页内取证，否则每个跨页表都会被判成缺号。
    """
    if not full_text:
        return False
    pattern = re.compile(_SEQUENCE_ROW_TEMPLATE.format(str(value)))
    return bool(pattern.search(full_text))


def _is_cross_page_sequence_item(item: Dict[str, Any]) -> bool:
    """是否为「跨页/续表」场景下的编号连续性结论（此类结论一律不采信）

    跨页续表不重复序号、合并单元格跨页、续表页只有表头无序号列，都是正常排版；
    此时任何「缺号/跳号」断言都不可判定，直接剔除。
    """
    field: str = str(item.get("field", "") or "")
    type_name: str = str(item.get("type", "") or "")
    summary: str = str(item.get("summary", "") or "")
    label: str = f"{field}{type_name}"
    if not any(keyword in label for keyword in SEQUENCE_TARGETS):
        return False
    return any(hint in summary for hint in _CROSS_PAGE_SEQUENCE_HINTS)


def number_coverage(scope_text: str, start: int, end: int) -> float:
    """区间 (start, end) 内编号在文本中的出现比例（区分「顺序错乱」与「真实缺号」）"""
    total = end - start - 1
    if total <= 0:
        return 0.0
    hits = 0
    for value in range(start + 1, end):
        if re.search(r"(?<!\d)" + str(value) + r"(?!\d)", scope_text):
            hits += 1
    return hits / total


def summary_numbers(summary: str) -> List[int]:
    """从 summary 抽取编号数值，剔除「第210页」这类页码引用与个位数噪声"""
    cleaned: str = re.sub(r"第\s*\d+\s*(?:[-~、,，]\s*\d+\s*)?页", " ", summary)
    cleaned = re.sub(r"\d+\s*页", " ", cleaned)
    numbers: List[int] = []
    for token in re.findall(r"\d{2,6}", cleaned):
        try:
            numbers.append(int(token))
        except (TypeError, ValueError):
            continue
    return numbers


def _chapter_exempt(item: Dict[str, Any], summary: str) -> bool:
    """章节序号是否豁免表格编号裁决

    章节序号属标题层级，文本层稳定可见，保留模型判定能力；
    但 summary 指向表内编号时（模型误归类），不豁免。
    """
    field_text: str = f"{item.get('field', '')}{item.get('type', '')}"
    return "章节" in field_text and not TABLE_CONTEXT_RE.search(summary)


# ---------------------------------------------------------------------------
# 断言检测器：把一条审核条目识别成可复核的断言
# ---------------------------------------------------------------------------

_GAP_KEYWORDS: Tuple[str, ...] = (
    "跳号",
    "跳至",
    "跳过",
    "缺号",
    "缺",
    "重号",
    "漏号",
    "断号",
    "不连续",
    "未连续",
    "缺失",
    "缺少",
    "缺第",
    "仅出现",
    "未出现",
    "只出现",
    "只到",
    "顺序错乱",
    "抽取错位",
    "显示为",
)
_RECAST_KEYWORDS: Tuple[str, ...] = (
    "写成",
    "误加",
    "误写",
    "多写",
    "少写",
    "错写",
    "应为",
    "多一位",
    "少一位",
    "位数错误",
    "多了一个",
    "少了一个",
    "前误加",
)
_GAP_PAIR_RE = re.compile(r"(\d{1,5})\s*(?:号)?\s*(?:跳至|跳到|跳跃至|直接跳到|直接到|→|->|至)\s*(\d{1,5})")
# 页码引用（含「第12、13页」「第 12~13 页」「12页」）：匹配断言前先剔除，
# 否则「缺少封面（第3页）」会把页码 3 当成被点名缺失的编号
_PAGE_REF_STRIP_RE = re.compile(r"第\s*\d+\s*(?:[-~、,，]\s*\d+\s*)?页|\d+\s*页")
# 点名缺失：允许「缺」与编号之间夹字段名词（缺序号5、6 / 缺少编号 12、13），
# 这类表述此前完全绕过守卫（既不裁决也不打日志）
_MISSING_RE = re.compile(
    r"(?:缺号|漏号|断号|缺少|缺失|缺)"
    r"[^0-9，。；;：:\n]{0,6}?"
    r"(?:第)?\s*([0-9]{1,5}(?:\s*[、,，和及与]\s*(?:第)?\s*[0-9]{1,5})*)"
)


def strip_page_refs(text: str) -> str:
    """剔除文本中的页码引用，只留业务编号（供断言提取使用）"""
    if not text:
        return ""
    return _PAGE_REF_STRIP_RE.sub(" ", text)


def _detect_recast(item: Dict[str, Any]) -> Optional[NumberClaim]:
    """位数写错类：「1199 写成 199」「200 前误加 1」"""
    summary: str = str(item.get("summary", "") or "")
    field_text: str = f"{item.get('field', '')}{item.get('type', '')}"
    if not any(keyword in summary for keyword in _RECAST_KEYWORDS):
        return None
    if not any(target in field_text for target in SEQUENCE_TARGETS):
        return None
    if _chapter_exempt(item, summary):
        return None
    numbers: List[int] = summary_numbers(summary)
    if not numbers:
        return None
    return NumberClaim(kind="recast", numbers=numbers)


def _detect_gap(item: Dict[str, Any]) -> Optional[NumberClaim]:
    """跳号/缺号类：「从 85 跳至 186」"""
    summary: str = str(item.get("summary", "") or "")
    field_text: str = f"{item.get('field', '')}{item.get('type', '')}"
    if not any(keyword in summary for keyword in _GAP_KEYWORDS):
        return None
    if not any(target in field_text for target in SEQUENCE_TARGETS):
        return None
    if _chapter_exempt(item, summary):
        return None
    # 点名缺失优先：像「从 85 跳至 186 后又回到 87，缺 86 号」这类折返序列，
    # 真正要复核的只有 86 一个数，不能按 85→186 的大区间覆盖率裁决。
    cleaned: str = strip_page_refs(summary)
    missing = _MISSING_RE.search(cleaned)
    if missing:
        numbers: List[int] = []
        for token in re.findall(r"\d{1,5}", missing.group(1)):
            try:
                numbers.append(int(token))
            except (TypeError, ValueError):
                continue
        if numbers:
            return NumberClaim(kind="missing", numbers=numbers)
    pair = _GAP_PAIR_RE.search(cleaned)
    if pair:
        try:
            start, end = int(pair.group(1)), int(pair.group(2))
        except (TypeError, ValueError):
            return None
        if end < start:
            start, end = end, start
        if end - start > 1 and end - start <= 20000:
            return NumberClaim(kind="gap", numbers=[start, end])
    return None


def _detect_page_continuity(item: Dict[str, Any]) -> Optional[NumberClaim]:
    """页码连续性类：系统规则职责，模型不应产出（保留检测位，便于后续接入页码台账）"""
    field_text: str = f"{item.get('field', '')}{item.get('type', '')}"
    if "页码" in field_text:
        return NumberClaim(kind="page_rule", numbers=[])
    return None


# ---------------------------------------------------------------------------
# 裁决策略：用原文证据决定这条断言能不能放行
# ---------------------------------------------------------------------------


def _verdict_recast(claim: NumberClaim, scope: str) -> Optional[str]:
    """位数写错：被质疑编号是否嵌在真实连续序列里

    若 199 与 200 都作为表格单元格编号存在，说明 199 是真实序列的一员，
    「1199 写成 199」只是把相邻 token 当成了同一序列。
    若被质疑编号存在、而模型推断的应有值在原文根本不存在，则是纯推断，同样丢弃。
    """
    if not claim.numbers:
        return None
    value: int = min(claim.numbers)
    if not cell_number_present(scope, value):
        return None
    if cell_number_present(scope, value + 1):
        return "drop"
    expected: List[int] = [number for number in claim.numbers if number != value]
    if expected and not any(cell_number_present(scope, number) for number in expected):
        return "drop"
    return None


def _verdict_gap(claim: NumberClaim, scope: str) -> Optional[str]:
    """跳号：区间内编号的覆盖率

    覆盖率高 → 编号都在、只是顺序被行拼接打乱（伪影）；覆盖率近乎为零 → 真实缺号。
    """
    if len(claim.numbers) < 2:
        return None
    ratio: float = number_coverage(scope, claim.numbers[0], claim.numbers[1])
    if ratio >= COVERAGE_RATIO:
        logger.info(
            "数字断言守卫：%s→%s 区间编号原文覆盖 %.0f%%，判为视觉行拼接导致的顺序伪影，已丢弃",
            claim.numbers[0],
            claim.numbers[1],
            ratio * 100,
        )
        return "drop"
    logger.info(
        "数字断言守卫：%s→%s 区间编号原文覆盖仅 %.0f%%，判为真实缺号，保留",
        claim.numbers[0],
        claim.numbers[1],
        ratio * 100,
    )
    return "verify"


def _verdict_missing(claim: NumberClaim, scope: str) -> Optional[str]:
    """点名缺失：这些编号是否其实作为表格编号存在

    先按「表格单元格编号」严格取证；再按「独立数字出现」兜一次——
    分片边界或行拼接会让编号在原页看不到，但它在相邻页/正文里是存在的，此时不能判缺号；
    最后按「拼接数字拆分」兜一次（1|28 被压成 128、8|6 被压成 86），避免相邻单元格压行被当成缺号。
    """
    if not claim.numbers:
        return None
    present: List[int] = [value for value in claim.numbers if cell_number_present(scope, value)]
    if len(present) == len(claim.numbers):
        logger.info(
            "数字断言守卫：点名的缺失编号 %s 在原文均已作为表格编号出现，判为伪影，已丢弃",
            claim.numbers[:5],
        )
        return "drop"
    loose: List[int] = [value for value in claim.numbers if _number_token_present(scope, value)]
    if len(loose) == len(claim.numbers):
        logger.info(
            "数字断言守卫：点名的缺失编号 %s 在原文以独立数字出现（跨页/行拼接），判为伪影，已丢弃",
            claim.numbers[:5],
        )
        return "drop"
    joined: List[int] = [value for value in claim.numbers if _joined_number_present(scope, value)]
    if len(joined) == len(claim.numbers):
        logger.info(
            "数字断言守卫：点名的缺失编号 %s 在原文以拼接数字出现（相邻单元格压行），判为伪影，已丢弃",
            claim.numbers[:5],
        )
        return "drop"
    return "verify"


def _verdict_page_rule(claim: NumberClaim, scope: str) -> Optional[str]:
    """页码类结论归系统规则，模型产出的一律丢弃"""
    return "drop"


_DETECTORS: Tuple[ClaimDetector, ...] = (
    _detect_recast,
    _detect_gap,
    _detect_page_continuity,
)
_VERDICTS: Dict[str, ClaimVerdict] = {
    "recast": _verdict_recast,
    "gap": _verdict_gap,
    "missing": _verdict_missing,
    "page_rule": _verdict_page_rule,
}


def guard_number_claims(
    items: List[Dict[str, Any]], quality: Any = None, report_text: str = ""
) -> List[Dict[str, Any]]:
    """数字类断言统一守卫入口

    Args:
        items: 审核条目列表
        quality: 抽取质量信号（当前各策略未使用，保留以便后续接入按页质量加权）
        report_text: 报告原文（含「【第N页】」标记时按页取证）

    Returns:
        过滤/标记后的条目列表。判为伪影的直接移除；核实为真实问题的打上
        `SEQUENCE_VERIFIED_KEY` 标记，避免被后续降级逻辑降成「待确认」。
    """
    if not items or not report_text:
        return items
    kept: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        if _is_cross_page_sequence_item(item):
            logger.info(
                "数字断言守卫：条目「%s」涉及跨页/续表，编号连续性不可判定，按口径直接剔除",
                str(item.get("field", ""))[:30],
            )
            continue
        claim: Optional[NumberClaim] = None
        for detector in _DETECTORS:
            try:
                claim = detector(item)
            except Exception as exc:  # 单个检测器异常不应影响整批条目
                logger.warning("数字断言守卫：检测器 %s 异常，跳过该条目：%s", detector.__name__, exc)
                claim = None
            if claim is not None:
                break
        if claim is None:
            kept.append(item)
            continue

        verdict_fn: Optional[ClaimVerdict] = _VERDICTS.get(claim.kind)
        if verdict_fn is None:
            kept.append(item)
            continue
        refs: List[int] = _item_pages(item)
        scope: str = page_scope_text(report_text, refs) if refs else report_text
        verdict: Optional[str] = verdict_fn(claim, scope)
        if verdict == "verify" and claim.kind == "missing" and report_text:
            if all(_sequence_row_present(report_text, value) for value in claim.numbers):
                logger.info(
                    "数字断言守卫：点名的缺失编号 %s 在全文以表格序号行出现（跨页续表），判为伪影，已丢弃",
                    claim.numbers[:5],
                )
                verdict = "drop"
        if verdict == "drop":
            continue
        if verdict == "verify":
            kept.append({**item, SEQUENCE_VERIFIED_KEY: True})
            continue
        kept.append(item)
    return kept


_PAGE_REF_RE = re.compile(r"第\s*(\d+)\s*页")
# 「第12、13页」「第 12~13 页」这类跨页表达
_PAGE_RANGE_RE = re.compile(r"第?\s*(\d+)\s*[、,，~-]\s*(\d+)\s*页")


def _item_pages(item: Dict[str, Any]) -> List[int]:
    """从条目里取涉及页码（各节点的页码落点字段不完全一致，这里统一兜一遍）"""
    pages: List[int] = []
    summary: str = str(item.get("summary", "") or "")
    for first, second in _PAGE_RANGE_RE.findall(summary):
        for token in (first, second):
            try:
                page = int(token)
            except (TypeError, ValueError):
                continue
            if page > 0 and page not in pages:
                pages.append(page)
    for token in _PAGE_REF_RE.findall(summary):
        try:
            page = int(token)
        except (TypeError, ValueError):
            continue
        if page > 0 and page not in pages:
            pages.append(page)
    for key in ("pages", "page", "pageNo", "page_refs"):
        raw: Any = item.get(key)
        if isinstance(raw, int) and raw > 0:
            if raw not in pages:
                pages.append(raw)
        elif isinstance(raw, (list, tuple)):
            for value in raw:
                if isinstance(value, int) and value > 0 and value not in pages:
                    pages.append(value)
    return pages

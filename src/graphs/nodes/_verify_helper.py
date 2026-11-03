"""抽取值回验：把「模型抽出来的值」逐字回查到原文，产出字段级坐标（页码 / 原文位置）

为什么需要：
模型在「被裁剪的片段」里抽字段时，最容易出现两类错误——
1. 值配错了标签（字段坐标错乱）：片段里上一字段的标签 + 下一字段的值被拼在一起；
2. 值被改写或凭空补全（幻觉）：日期格式被"顺手改正"、编号被补全。
这两类错误从结构化结果本身完全看不出来，必须回到原文做**确定性回验**：
1. 值必须能在原文中逐字命中（去空白后比较，容忍换行/空格差异）；
2. 命中位置之前最近的页标记即该字段所在页码，供审核侧定位「第N页」；
3. 命中不到就标 `verified=False`，审核侧据此降级为「待确认」，
   而不是把「抽取错配」判成「报告不合规」。
"""
import re
from typing import Any, Dict, List, Optional, Tuple

# 页标记（PDF 按页抽取 / 扫描件逐页 OCR 写入）
_PAGE_MARKER_RE = re.compile(r"【第(\d+)页】")
# 小于该长度的值不参与回验（如「无」「/」「1」这类值在原文到处都有，回验没有意义）
MIN_VERIFY_LEN = 2
# 回验字段数上限，避免超长结构化结果把元数据撑爆
MAX_VERIFY_FIELDS = 300
# 派生字段：由本工作流计算生成（非原文抽取），回验必然不命中，需排除在命中率之外
DERIVED_FIELD_PREFIXES: Tuple[str, ...] = (
    "reportId",
    "reportDate",
    "numberDetail",
    "dbStoreResult",
)
# 组合值分隔符：日期区间、多标准、多人员等按分隔符拆开分别回验
_VALUE_SPLIT_RE = re.compile(r"[；;、\n]+")
# 日期写法：模型输出 ISO，原文常见「2026年2月26日 / 2026/02/26 / 20260226」
_DATE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$"),
    re.compile(r"^(\d{4})年(\d{1,2})月(\d{1,2})日?$"),
    re.compile(r"^(\d{4})(\d{2})(\d{2})$"),
)


def normalize_for_match(text: str) -> str:
    """回验用的归一：去掉全部空白（换行/空格/全角空格），其余字符保持原样"""
    return re.sub(r"\s+", "", text or "")


class SourceIndex:
    """原文索引：归一化文本 + 每个字符所属页码

    只做一次归一化，之后每个字段的 $O(n)$ 查找都在这份文本上做；
    页码按「字符所属页」记录，命中位置可直接反查页码，不需要再次扫描全文。
    """

    def __init__(self, source: str) -> None:
        self.raw: str = source or ""
        chars: List[str] = []
        pages: List[int] = []
        current_page: int = 0
        position: int = 0
        length: int = len(self.raw)
        while position < length:
            if self.raw[position] == "【":
                matched = _PAGE_MARKER_RE.match(self.raw, position)
                if matched:
                    try:
                        current_page = int(matched.group(1))
                    except (TypeError, ValueError):
                        current_page = current_page
                    position = matched.end()
                    continue
            char: str = self.raw[position]
            if not char.isspace():
                chars.append(char)
                pages.append(current_page)
            position += 1
        self.text: str = "".join(chars)
        self.pages: List[int] = pages

    def locate(self, value: str) -> Tuple[bool, int, int]:
        """返回 (是否命中, 命中位置, 所在页码)"""
        needle: str = normalize_for_match(value)
        if len(needle) < MIN_VERIFY_LEN or not self.text:
            return False, -1, 0
        position: int = self.text.find(needle)
        if position < 0:
            return False, -1, 0
        if position >= len(self.pages):
            position = len(self.pages) - 1
        return True, position, self.pages[position]

    def page_of_text(self, value: str) -> int:
        """值所在页码；未命中返回 0"""
        hit, _position, page_no = self.locate(value)
        return page_no if hit else 0


def _date_variants(value: str) -> List[str]:
    """把一个日期值展开成原文可能出现的写法（2026-02-26 / 2026/2/26 / 2026年2月26日 / 20260226）

    模型输出统一为 ISO 日期，但原文多为「2026 年 2 月 26 日」或「2026/02/26」；
    不做等价展开会把所有日期都判成「原文未命中」，让回验失去意义。
    """
    text: str = value.strip()
    matched: Optional[re.Match[str]] = None
    for pattern in _DATE_PATTERNS:
        matched = pattern.match(text)
        if matched:
            break
    if not matched:
        return []
    try:
        year, month, day = int(matched.group(1)), int(matched.group(2)), int(matched.group(3))
    except (TypeError, ValueError, IndexError):
        return []
    if not (1900 <= year <= 2200 and 1 <= month <= 12 and 1 <= day <= 31):
        return []
    return [
        f"{year}年{month}月{day}日",
        f"{year}年{month:02d}月{day:02d}日",
        f"{year}-{month:02d}-{day:02d}",
        f"{year}/{month:02d}/{day:02d}",
        f"{year}.{month:02d}.{day:02d}",
        f"{year}{month:02d}{day:02d}",
    ]


def _verify_value(index: SourceIndex, value: str) -> Dict[str, Any]:
    """单个值的回验：整体命中即通过；整体不命中时按分隔符拆开逐段回验（容忍多个标准/人员拼接）"""
    clean: str = str(value or "").strip()
    hit, position, page_no = index.locate(clean)
    if hit:
        return {"value": clean[:200], "verified": True, "page": page_no, "parts": []}
    # 日期写法归一（2026-02-26 ↔ 2026年2月26日）
    for variant in _date_variants(clean):
        variant_hit, _variant_pos, variant_page = index.locate(variant)
        if variant_hit:
            return {"value": clean[:200], "verified": True, "page": variant_page, "parts": [], "as": variant}
    parts: List[str] = [
        part.strip()
        for part in _VALUE_SPLIT_RE.split(clean)
        if len(normalize_for_match(part)) >= MIN_VERIFY_LEN
    ]
    if len(parts) > 1:
        detail: List[Dict[str, Any]] = []
        for part in parts:
            part_hit, _part_pos, part_page = index.locate(part)
            detail.append({"value": part[:120], "verified": part_hit, "page": part_page})
        verified_count: int = sum(1 for item in detail if item.get("verified"))
        return {
            "value": clean[:200],
            "verified": verified_count == len(detail),
            "page": next((item["page"] for item in detail if item.get("verified")), 0),
            "parts": detail,
            "missing_parts": [item["value"] for item in detail if not item.get("verified")],
        }
    return {"value": clean[:200], "verified": False, "page": 0, "parts": []}


def _walk_leaves(data: Any, prefix: str = "") -> List[Tuple[str, str]]:
    """遍历结构化数据，收集 (字段路径, 标量值)；只回验字符串叶子节点"""
    leaves: List[Tuple[str, str]] = []
    if isinstance(data, dict):
        for key, value in data.items():
            path: str = f"{prefix}.{key}" if prefix else str(key)
            leaves.extend(_walk_leaves(value, path))
    elif isinstance(data, (list, tuple)):
        for position, value in enumerate(data):
            path = f"{prefix}[{position}]"
            leaves.extend(_walk_leaves(value, path))
    elif isinstance(data, str):
        if data.strip():
            leaves.append((prefix, data.strip()))
    return leaves


def _is_derived_path(path: str) -> bool:
    """派生字段（由工作流计算生成，非原文抽取）不参与回验"""
    head: str = path.split(".")[-1].split("[")[0]
    return any(head == prefix for prefix in DERIVED_FIELD_PREFIXES)


def verify_fields(data: Any, source_text: str, max_fields: int = MAX_VERIFY_FIELDS) -> Dict[str, Any]:
    """回验结构化数据中的每个标量值，返回 {字段路径: {value, verified, page}} + 汇总

    返回值直接写入 GlobalState.reportDataMeta / StructuredExtractOutput.reportDataMeta，
    供审核节点判断「该值是否来自原文」以及「在第几页」。
    """
    if not source_text or not source_text.strip():
        return {"fields": {}, "summary": {"checked": 0, "verified": 0, "unverified": 0, "pass_ratio": 0.0}}
    index = SourceIndex(source_text)
    if not index.text:
        return {"fields": {}, "summary": {"checked": 0, "verified": 0, "unverified": 0, "pass_ratio": 0.0}}
    field_meta: Dict[str, Any] = {}
    checked: int = 0
    verified: int = 0
    skipped: int = 0
    for path, value in _walk_leaves(data):
        if checked >= max_fields:
            break
        if _is_derived_path(path):
            skipped += 1
            continue
        result: Dict[str, Any] = _verify_value(index, value)
        field_meta[path] = result
        checked += 1
        if result.get("verified"):
            verified += 1
    unverified = checked - verified
    summary: Dict[str, Any] = {
        "checked": checked,
        "verified": verified,
        "unverified": unverified,
        "skipped": skipped,
        "pass_ratio": round(verified / checked, 4) if checked else 0.0,
        "unverified_fields": [path for path, item in field_meta.items() if not item.get("verified")][:20],
    }
    return {"fields": field_meta, "summary": summary}

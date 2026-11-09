"""检测结果行抽取：从报告/原始记录文本中确定性抽取「样品编号 + 检测项目 + 结果值(单位)」

设计目标（供报告结果一致性审核节点使用）：
1. **不做语义推断**：只按「表格行 / 标签:值 / 数值+单位」等确定性规则抽取，
   模型只负责在无法确定性判定的场景下补充说明，数值一致性一律由本模块比对；
2. **可回溯**：每条候选行保留原文行（`line`）与来源（`source`），供证据复核使用；
3. **保守**：抽不到就返回空列表，由调用方按「直接通过」处理，不做猜测。
"""
import re
from typing import Any, Dict, List, Optional, Tuple

# 结果单位白名单（按长度降序匹配，避免 MPa 被 m 抢先匹配）
UNITS: Tuple[str, ...] = (
    "N/mm²",
    "N/mm2",
    "kN·m",
    "kg/m³",
    "kg/m3",
    "g/cm³",
    "g/cm3",
    "mol/L",
    "MPa",
    "kPa",
    "%RH",
    "℃",
    "°C",
    "mL",
    "μm",
    "kN",
    "mm",
    "cm",
    "um",
    "kg",
    "mg",
    "min",
    "pH",
    "kN",
    "%",
    "mm",
    "cm",
    "μm",
    "um",
    "kg",
    "mg",
    "mL",
    "min",
    "N",
    "m",
    "g",
    "L",
    "h",
    "s",
    "d",
    "次",
    "个",
    "根",
    "块",
    "件",
    "组",
)

_UNIT_ALT: str = "|".join(re.escape(unit) for unit in sorted(set(UNITS), key=len, reverse=True))
# 数值 + 可选单位（前后不能紧邻字母数字，避免把编号、标准年号当结果）
_VALUE_RE: re.Pattern[str] = re.compile(
    rf"(?<![0-9A-Za-z.\-])(-?\d+(?:\.\d+)?)\s*({_UNIT_ALT})?(?![0-9A-Za-z])"
)
# 日期（2023-07-15 / 2023年7月15日 / 2023/7/15）
_DATE_RE: re.Pattern[str] = re.compile(r"\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}")
# 标准编号（GB/T 50081-2019、JGJ/T 23-2011、JTG E30-2005）
_STD_RE: re.Pattern[str] = re.compile(
    r"(?:GB|JGJ|JTG|CJJ|CJ|DB|JC|TB|SL|HG|SH|SY|YB|AQ|HJ)\s*/?\s*T?\s*\d+(?:\.\d+)?(?:-|\s*—\s*)\d{2,4}"
)
# 样品编号（YP-001 / BG20230710001 / ABC-12A）
_SAMPLE_RE: re.Pattern[str] = re.compile(r"[A-Za-z]{1,5}[-—]?\d{2,}[A-Za-z0-9\-—]*")
_SAMPLE_LABEL_RE: re.Pattern[str] = re.compile(r"(?:样品编号|试样编号|样品号)\s*[:：]\s*([^\s，,；;]+)")
# 页眉页脚噪声特征
_NOISE_KEYWORDS: Tuple[str, ...] = ("检测报告", "原始记录", "第", "页", "共", "批准", "审核", "编制")
_PAGE_RE: re.Pattern[str] = re.compile(r"(第\s*\d+\s*页|共\s*\d+\s*页|Page\s*\d+\s*(of|/)\s*\d+)", re.IGNORECASE)
_LABEL_SEP_RE: re.Pattern[str] = re.compile(r"[:：]")
_CHINESE_RE: re.Pattern[str] = re.compile(r"[\u4e00-\u9fa5]")
_NUMBER_RE: re.Pattern[str] = re.compile(r"-?\d+(?:\.\d+)?")

# 数值一致性容差：相对 0.5%（覆盖有效位数舍入），绝对 1e-6
REL_TOLERANCE: float = 0.005
ABS_TOLERANCE: float = 1e-6
# 单份文本最多保留的候选行数（防止超长文档把提示词撑爆）
MAX_ROWS_PER_SOURCE: int = 60
MIN_LINE_CHARS: int = 2


def normalize_item(name: Any) -> str:
    """归一化检测项目名：去空白/括号内容/标点，用于两侧对齐"""
    text: str = str(name or "").strip()
    if not text:
        return ""
    text = re.sub(r"[（(][^）)]*[）)]", "", text)
    text = re.sub(r"[\s:：、,，;；。.·\-—_/]+", "", text)
    return text


def numeric_of(value: Any) -> Optional[float]:
    """把结果值解析为数值，无法解析返回 None"""
    text: str = str(value or "").strip()
    if not text:
        return None
    match: Optional[re.Match[str]] = _NUMBER_RE.search(text)
    if match is None:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def values_close(left: Any, right: Any) -> bool:
    """数值/文本结果一致性判定（数值按容差，文本按归一化等值）"""
    left_num: Optional[float] = numeric_of(left)
    right_num: Optional[float] = numeric_of(right)
    if left_num is not None and right_num is not None:
        diff: float = abs(left_num - right_num)
        if diff <= ABS_TOLERANCE:
            return True
        base: float = max(abs(left_num), abs(right_num))
        return base > 0 and diff / base <= REL_TOLERANCE
    left_text: str = normalize_item(left)
    right_text: str = normalize_item(right)
    if not left_text or not right_text:
        return False
    return left_text == right_text


def _is_noise_line(line: str) -> bool:
    """判断是否为页眉/页脚/标准条款等噪声行"""
    text: str = line.strip()
    if len(text) < MIN_LINE_CHARS:
        return True
    # 页码行（第 1 页 共 3 页）
    if _PAGE_RE.search(text):
        return True
    # 整行只有标准编号（无结果值）
    if _STD_RE.search(text) and not _VALUE_RE.search(_STD_RE.sub(" ", text)):
        return True
    # 多个页眉页脚特征词同时命中
    hits: int = sum(1 for keyword in _NOISE_KEYWORDS if keyword in text)
    if hits >= 2:
        return True
    return False


def _extract_sample(line: str, fallback: str = "") -> str:
    """从行内提取样品编号（优先「样品编号：」标签，其次样品编号样式 token）"""
    labeled: Optional[re.Match[str]] = _SAMPLE_LABEL_RE.search(line)
    if labeled is not None:
        return labeled.group(1).strip()
    match: Optional[re.Match[str]] = _SAMPLE_RE.search(line)
    if match is not None:
        return match.group(0).strip()
    return fallback.strip()


def _extract_item(line: str) -> str:
    """从行内提取检测项目名（优先「项目:」前缀，其次行内中文片段）"""
    stripped: str = line.strip()
    parts: List[str] = _LABEL_SEP_RE.split(stripped, maxsplit=1)
    if len(parts) == 2:
        label: str = parts[0].strip(" -|·\t")
        label = _SAMPLE_LABEL_RE.sub("", label).strip()
        if label and _CHINESE_RE.search(label) and len(label) <= 30 and not re.search(r"\d", label):
            return label
    chinese: str = "".join(_CHINESE_RE.findall(stripped)[:12])
    return chinese


def _extract_values(line: str) -> List[Tuple[float, str]]:
    """抽取行内所有「数值 + 单位」（排除日期与标准编号中的数字）"""
    cleaned: str = _DATE_RE.sub(" ", line)
    cleaned = _STD_RE.sub(" ", cleaned)
    values: List[Tuple[float, str]] = []
    for match in _VALUE_RE.finditer(cleaned):
        try:
            number: float = float(match.group(1))
        except ValueError:
            continue
        unit: str = str(match.group(2) or "").strip()
        values.append((number, unit))
    return values


def extract_result_rows(text: Any, source: str = "") -> List[Dict[str, Any]]:
    """从文本中抽取检测结果候选行

    返回每项：{sample, test_item, value, unit, numeric, values, line, source}
    - `value` 为面向人阅读的结果原文（数值 + 单位），`numeric` 为解析出的数值（可空）；
    - `values` 为整行全部数值（用于「多试件/平均值」场景的兜底比对）。
    """
    raw: str = str(text or "")
    if not raw.strip():
        return []
    rows: List[Dict[str, Any]] = []
    current_sample: str = ""
    for line in raw.splitlines():
        text_line: str = line.strip()
        if not text_line or _is_noise_line(text_line):
            continue
        sample: str = _extract_sample(text_line, current_sample)
        if sample:
            current_sample = sample
        values: List[Tuple[float, str]] = _extract_values(text_line)
        if not values:
            continue
        item: str = _extract_item(text_line)
        if not item:
            continue
        numbers: List[float] = [value for value, _ in values]
        picked: Tuple[float, str] = values[-1]
        for value, unit in reversed(values):
            if unit:
                picked = (value, unit)
                break
        value_text: str = f"{picked[0]:g}{picked[1]}"
        rows.append(
            {
                "sample": sample,
                "test_item": item,
                "value": value_text,
                "unit": picked[1],
                "numeric": picked[0],
                "values": numbers,
                "line": text_line[:300],
                "source": source,
            }
        )
        if len(rows) >= MAX_ROWS_PER_SOURCE:
            break
    return rows


def rows_by_item(rows: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """按「样品 + 检测项目」归组（样品为空时按项目归组）"""
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        sample: str = str(row.get("sample", "") or "").strip()
        item: str = normalize_item(row.get("test_item", ""))
        if not item:
            continue
        grouped.setdefault(f"{sample}|{item}", []).append(row)
    return grouped


def match_result(rpt_value: Any, org_values: List[Any]) -> Optional[bool]:
    """判定报告结果与原始记录结果是否一致

    规则（任一成立即一致）：
    1. 与原始记录任一结果值一致；
    2. 与原始记录多个结果值的平均值一致（原始记录按试件逐条记录、报告给平均值）。
    两侧都没有可用数值/文本时返回 None。
    """
    candidates: List[Any] = [value for value in org_values if str(value or "").strip()]
    if not str(rpt_value or "").strip() or not candidates:
        return None
    if any(values_close(rpt_value, candidate) for candidate in candidates):
        return True

    numbers: List[float] = [
        number for number in (numeric_of(candidate) for candidate in candidates) if number is not None
    ]
    rpt_number: Optional[float] = numeric_of(rpt_value)
    if rpt_number is not None and len(numbers) >= 2:
        average: float = sum(numbers) / len(numbers)
        if values_close(rpt_value, f"{average:g}"):
            return True
    return False


def extract_recompute_candidates(text: Any) -> List[Dict[str, Any]]:
    """抽取「平均值/代表值」类可重算行：由行内分项值重算并与报告值比对

    仅处理形如「抗压强度：35.1 35.6 36.0 平均值 35.6 MPa」这类同行多值场景，
    分项不足 2 个或结果值缺失时跳过（不猜测）。
    """
    raw: str = str(text or "")
    if not raw.strip():
        return []
    results: List[Dict[str, Any]] = []
    for line in raw.splitlines():
        text_line: str = line.strip()
        if not text_line or not re.search(r"平均值|均值|代表值", text_line):
            continue
        values: List[Tuple[float, str]] = _extract_values(text_line)
        if len(values) < 3:
            continue
        numbers: List[float] = [value for value, _ in values]
        unit: str = values[-1][1]
        reported: float = numbers[-1]
        parts: List[float] = numbers[:-1]
        if len(parts) < 2:
            continue
        computed: float = sum(parts) / len(parts)
        results.append(
            {
                "sample": _extract_sample(text_line),
                "test_item": _extract_item(text_line),
                "recomputed": f"{computed:g}{unit}",
                "reported": f"{reported:g}{unit}",
                "match": values_close(f"{computed:g}", f"{reported:g}"),
                "line": text_line[:300],
            }
        )
    return results


def numbers_in(text: Any) -> List[float]:
    """抽取文本中的全部数值（用于「报告结果 + 分项值」重算场景）"""
    values: List[float] = []
    for match in _NUMBER_RE.finditer(str(text or "")):
        try:
            values.append(float(match.group(0)))
        except ValueError:
            continue
    return values


def extract_values(text: Any) -> List[Tuple[float, str]]:
    """抽取文本中的「数值 + 单位」对（自动排除日期与标准编号中的数字）"""
    return _extract_values(str(text or ""))

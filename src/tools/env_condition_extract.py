"""原始记录环境条件（温度/湿度）抽取与符合性判定工具

职责划分：
1. 大模型只做「抽取」：从原始记录原文中取出实际温湿度记录、检测依据条款原文与出处；
2. 数值比较全部由代码完成（区间解析 + 判定 + 最差口径），保证结论可复现、不被模型幻觉影响；
3. 实际值或标准要求取不到时不做判断（match=None，status=需确认）。
"""
import json
import logging
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from langchain_core.runnables import RunnableConfig

from coze_coding_utils.runtime_ctx.context import Context
from graphs.nodes._doc_text_cache import read_doc_text
from graphs.nodes._llm_helper import safe_call_review_llm

logger = logging.getLogger(__name__)

# 审核结论
STATUS_PASS: str = "通过"
STATUS_FAIL: str = "不通过"
STATUS_PENDING: str = "需确认"
# 单项判定
MATCH_OK: str = "符合"
MATCH_BAD: str = "不符合"

# 单次审核的最大文件数（超出部分直接给出需确认，避免长尾耗时不可控）
MAX_FILES: int = 10
# 送入模型的原文窗口预算（字符）
FOCUS_CHARS: int = 3000
# 关键词锚点：命中位置前后取窗口
FOCUS_KEYWORDS: Tuple[str, ...] = (
    "环境条件",
    "环境温度",
    "相对湿度",
    "湿度",
    "温度",
    "试验条件",
    "检测依据",
    "依据标准",
    "温湿度",
)
# 标准编号（形如 GB/T 1234-2020）在区间解析前先剔除，避免把编号里的年份当区间
_STD_CODE_RE = re.compile(
    r"(?:GB|GBT|JGJ|JTG|JTST|JTS|JT|SL|DL|CJJ|CECS|TB|CJ|HJ|QB|ISO|ASTM|EN|BS|DIN|JIS)"
    r"\s*/?\s*[A-Z]*\s*\d+(?:\.\d+)?\s*[-—–~～]\s*\d{2,4}",
    re.IGNORECASE,
)
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
# 区间两端可能各带单位（20℃~24℃、50%RH~70%RH）或只有一端带单位（20~24℃）
_UNIT_GAP = r"(?:℃|°C|度|%RH|%|RH|kPa|Pa|\s)*"
_RANGE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*"
    + _UNIT_GAP
    + r"\s*(?:~|～|至|到|—|–|-)\s*"
    + _UNIT_GAP
    + r"\s*(\d+(?:\.\d+)?)"
)
_PLUS_MINUS_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*"
    + _UNIT_GAP
    + r"\s*(?:±|\+/-|\+-|正负)\s*"
    + _UNIT_GAP
    + r"\s*(\d+(?:\.\d+)?)"
)
_UPPER_RE = re.compile(r"(?:≤|<=|不大于|不超过|不得超过|不高于|最高(?:为|不超过)?|以上限)")
_LOWER_RE = re.compile(r"(?:≥|>=|不小于|不低于|不得低于|最低(?:为|不低于)?|以下限)")


def file_name_of(url: str) -> str:
    """从文件 URL 中解析文件名"""
    if not isinstance(url, str) or not url.strip():
        return ""
    path = urlparse(url).path
    name = os.path.basename(path)
    return unquote(name) if name else ""


def to_float(value: Any) -> Optional[float]:
    """安全转数值：None/空串/非数字返回 None"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace("，", ".").replace("。", ".")
        if not text or text.lower() in ("null", "none", "无", "未提供"):
            return None
        matched = _NUM_RE.search(text)
        if matched:
            try:
                return float(matched.group(0))
            except ValueError:
                return None
    return None


def _normalize(text: str) -> str:
    """归一全文符号：全角转半角、统一比较符号"""
    raw = str(text or "")
    trans: Dict[int, int] = {
        0xFF05: ord("%"),
        0xFF5E: ord("~"),
        0x301C: ord("~"),
        0xFF0B: ord("+"),
        0x2212: ord("-"),
        0xFF0D: ord("-"),
        0xFF1E: ord(">"),
        0xFF1C: ord("<"),
        0xFF1D: ord("="),
    }
    return raw.translate(trans)


def parse_limits(text: str) -> Tuple[Optional[float], Optional[float]]:
    """把标准温湿度要求原文解析为 (下限, 上限)；无法解析返回 (None, None)"""
    cleaned: str = _STD_CODE_RE.sub(" ", _normalize(text)).strip()
    if not cleaned:
        return None, None

    # 20±2℃ / 20 +2/-1℃
    matched = _PLUS_MINUS_RE.search(cleaned)
    if matched:
        base = float(matched.group(1))
        tol = float(matched.group(2))
        return round(base - tol, 4), round(base + tol, 4)

    # 20~24℃ / 20℃-24℃ / 20 至 24
    matched = _RANGE_RE.search(cleaned)
    if matched:
        first = float(matched.group(1))
        second = float(matched.group(2))
        return min(first, second), max(first, second)

    # 单侧限值：≤30 / 不大于 30 / ≥50 / 不低于 50
    numbers: List[float] = []
    for num in _NUM_RE.findall(cleaned):
        try:
            numbers.append(float(num))
        except ValueError:
            continue
    if not numbers:
        return None, None
    value = numbers[0]
    if _UPPER_RE.search(cleaned):
        return None, value
    if _LOWER_RE.search(cleaned):
        return value, None
    # 仅给出单一数值且无允许偏差：区间不可解析，不做判断
    return None, None


def judge(actual: Optional[float], lower: Optional[float], upper: Optional[float]) -> Optional[str]:
    """判定单次实测值是否符合区间：符合/不符合；无法判定返回 None"""
    if actual is None or (lower is None and upper is None):
        return None
    if lower is not None and actual < lower - 1e-9:
        return MATCH_BAD
    if upper is not None and actual > upper + 1e-9:
        return MATCH_BAD
    return MATCH_OK


def range_text(lower: Optional[float], upper: Optional[float], unit: str = "") -> str:
    """区间可读文本"""
    if lower is not None and upper is not None:
        return f"{_fmt(lower)}~{_fmt(upper)}{unit}"
    if upper is not None:
        return f"≤{_fmt(upper)}{unit}"
    if lower is not None:
        return f"≥{_fmt(lower)}{unit}"
    return ""


def _fmt(value: float) -> str:
    """数值格式化：整数值省略小数位"""
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def focus_text(text: str, limit: int = FOCUS_CHARS) -> str:
    """按环境条件相关关键词取窗口，长文只送关键片段"""
    raw = str(text or "")
    if len(raw) <= limit:
        return raw
    picks: List[str] = []
    used: int = 0
    for keyword in FOCUS_KEYWORDS:
        for matched in re.finditer(re.escape(keyword), raw):
            start = max(0, matched.start() - 160)
            end = min(len(raw), matched.start() + 360)
            snippet = raw[start:end]
            if any(snippet[:40] in picked for picked in picks):
                continue
            picks.append(snippet)
            used += len(snippet)
            if used >= limit:
                break
        if used >= limit:
            break
    if not picks:
        return raw[:limit]
    return "……".join(picks)[:limit]


def pending_item(file_name: str, summary: str) -> Dict[str, Any]:
    """构造一条“需确认”条目（未取到实际值或标准要求时使用）"""
    return {
        "file_name": file_name,
        "status": STATUS_PENDING,
        "temp_required": "",
        "temp_actual": None,
        "temp_match": None,
        "temp_lower_limit": None,
        "temp_upper_limit": None,
        "humidity_required": "",
        "humidity_actual": None,
        "humidity_match": None,
        "humidity_lower_limit": None,
        "humidity_upper_limit": None,
        "temp_summary": summary,
        "humidity_summary": summary,
        "standard_source": "",
    }


def _evaluate(
    label: str,
    required: str,
    values: List[Optional[float]],
    lower: Optional[float],
    upper: Optional[float],
    unit: str,
) -> Tuple[Optional[str], Optional[float], Optional[str]]:
    """对单个指标做判定，返回 (match, actual, summary)"""
    valid: List[float] = [value for value in values if value is not None]
    if not valid:
        return None, None, f"未从原始记录中获取到{label}记录值，不进行判断"
    if not required:
        return None, valid[0], f"原始记录未标注{label}标准要求（检测依据条款），不进行判断"
    if lower is None and upper is None:
        return None, valid[0], f"标准{label}要求「{required}」无法解析出允许区间，不进行判断"

    bad_values: List[float] = [value for value in valid if judge(value, lower, upper) == MATCH_BAD]
    allowed = range_text(lower, upper, unit)
    if bad_values:
        actual = _worst(bad_values, lower, upper)
        detail = "、".join(f"{_fmt(value)}{unit}" for value in sorted(bad_values))
        return (
            MATCH_BAD,
            actual,
            f"实测{label}{detail}，超出标准要求「{required}」（允许区间 {allowed}）",
        )
    return MATCH_OK, valid[0], None


def _worst(values: List[float], lower: Optional[float], upper: Optional[float]) -> float:
    """多时段记录取最差：偏离允许区间最远的那个值"""
    worst = values[0]
    worst_gap = -1.0
    for value in values:
        gap = 0.0
        if lower is not None and value < lower:
            gap = lower - value
        if upper is not None and value > upper:
            gap = max(gap, value - upper)
        if gap > worst_gap:
            worst_gap = gap
            worst = value
    return worst


def finalize_item(extracted: Dict[str, Any], fallback_name: str) -> Dict[str, Any]:
    """把模型抽取结果补全为标准 originTepAudit 条目（判定、限值、原因均由代码生成）"""
    file_name = str(extracted.get("file_name") or fallback_name or "").strip()
    standard_source = str(extracted.get("standard_source") or "").strip()
    temp_required = str(extracted.get("temp_required") or "").strip()
    humidity_required = str(extracted.get("humidity_required") or "").strip()

    raw_records = extracted.get("records")
    records: List[Dict[str, Any]] = []
    if isinstance(raw_records, list):
        for row in raw_records:
            if isinstance(row, dict):
                records.append(row)

    temp_values: List[Optional[float]] = [to_float(row.get("temp_actual")) for row in records]
    humidity_values: List[Optional[float]] = [to_float(row.get("humidity_actual")) for row in records]

    temp_lower, temp_upper = parse_limits(temp_required)
    humidity_lower, humidity_upper = parse_limits(humidity_required)

    temp_match, temp_actual, temp_summary = _evaluate(
        "温度", temp_required, temp_values, temp_lower, temp_upper, "℃"
    )
    humidity_match, humidity_actual, humidity_summary = _evaluate(
        "湿度", humidity_required, humidity_values, humidity_lower, humidity_upper, "%RH"
    )

    if MATCH_BAD in (temp_match, humidity_match):
        status = STATUS_FAIL
    elif temp_match is None or humidity_match is None:
        status = STATUS_PENDING
    else:
        status = STATUS_PASS

    return {
        "file_name": file_name,
        "status": status,
        "temp_required": temp_required,
        "temp_actual": temp_actual,
        "temp_match": temp_match,
        "temp_lower_limit": temp_lower,
        "temp_upper_limit": temp_upper,
        "humidity_required": humidity_required,
        "humidity_actual": humidity_actual,
        "humidity_match": humidity_match,
        "humidity_lower_limit": humidity_lower,
        "humidity_upper_limit": humidity_upper,
        "temp_summary": temp_summary,
        "humidity_summary": humidity_summary,
        "standard_source": standard_source,
    }


def _item_field(item: Any, key: str, default: Any = "") -> Any:
    """兼容 dict 与 pydantic 模型两种入参取值"""
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def to_dicts(items: Optional[Iterable[Any]]) -> List[Dict[str, Any]]:
    """把 originTepAudit 条目统一转成 dict 列表（渲染层使用）"""
    result: List[Dict[str, Any]] = []
    for item in items or []:
        if isinstance(item, dict):
            result.append({str(key): value for key, value in item.items()})
        elif hasattr(item, "model_dump"):
            dumped = item.model_dump()
            if isinstance(dumped, dict):
                result.append(dumped)
    return result


def _fmt_actual(value: Optional[float], unit: str) -> str:
    """实际值格式化：数值 + 单位（未取到返回空串）"""
    if value is None:
        return ""
    return f"{value:g}{unit}"


def _match_to_sub_status(match: Optional[str]) -> str:
    """单项判定（符合/不符合/None）→ 子项结论（通过/不通过/需确认）"""
    if match == MATCH_OK:
        return STATUS_PASS
    if match == MATCH_BAD:
        return STATUS_FAIL
    return STATUS_PENDING


def build_tep_details(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把单份温湿度审核结果展开为 details 清单（一条温度、一条湿度）

    每条字段严格对齐输出契约：index / tempActual / tempRequired / subStatus / summary。
    tempActual 与 tempRequired 表示「该检查项（温度或湿度）的实际值与标准要求值」，
    湿度项同样写入这两个字段（结构不变），具体项由 summary 文案标注「温度/湿度」。
    """
    details: List[Dict[str, Any]] = []
    specs: Tuple[Tuple[str, str, str, str, str, str], ...] = (
        ("温度", "temp_actual", "temp_required", "temp_match", "temp_summary", "℃"),
        ("湿度", "humidity_actual", "humidity_required", "humidity_match", "humidity_summary", "%RH"),
    )
    for offset, (label, actual_key, required_key, match_key, summary_key, unit) in enumerate(specs, start=1):
        actual: Optional[float] = to_float(item.get(actual_key))
        required: str = str(item.get(required_key) or "").strip()
        raw_match: Any = item.get(match_key)
        match: Optional[str] = raw_match if isinstance(raw_match, str) else None
        sub_status: str = _match_to_sub_status(match)
        summary_text: str = str(item.get(summary_key) or "").strip()
        if not summary_text:
            if sub_status == STATUS_PASS:
                summary_text = "实际值符合标准允许区间"
            elif sub_status == STATUS_FAIL:
                summary_text = "实际值超出标准允许区间"
            else:
                summary_text = "未获取到实际记录值或标准要求，本次不判断"
        if label not in summary_text:
            summary_text = f"{label}：{summary_text}"
        details.append(
            {
                "index": offset,
                "tempActual": _fmt_actual(actual, unit),
                "tempRequired": required or f"未获取到标准{label}要求",
                "subStatus": sub_status,
                "summary": summary_text,
            }
        )
    return details


def _payload_file_items(payload: Any) -> List[Dict[str, Any]]:
    """从分组结果（JSON 字符串或 dict）中取出 fileItem 列表"""
    data: Dict[str, Any] = {}
    if isinstance(payload, dict):
        data = payload
    else:
        try:
            parsed: Any = json.loads(payload) if payload else {}
            data = parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return []
    rows: Any = data.get("fileItem")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def env_audit_parts(payload: Any) -> Tuple[List[str], List[str], str]:
    """把 originTepAudit（fileItem 分组结果）汇总为 (问题清单, 需确认清单, 维度状态)"""
    issues: List[str] = []
    pending: List[str] = []
    statuses: List[str] = []
    for row in _payload_file_items(payload):
        file_name: str = str(row.get("fileName", "") or "").strip() or "原始记录"
        item_status: str = str(row.get("itemStatus", "") or "").strip()
        if not item_status:
            continue
        statuses.append(item_status)
        raw_details: Any = row.get("details")
        details: List[Dict[str, Any]] = (
            [detail for detail in raw_details if isinstance(detail, dict)]
            if isinstance(raw_details, list)
            else []
        )
        if item_status == STATUS_FAIL:
            for detail in details:
                if str(detail.get("subStatus", "") or "").strip() != STATUS_FAIL:
                    continue
                text: str = str(detail.get("summary", "") or "").strip()
                issues.append(f"环境条件（{file_name}）：{text or '实测值超出标准允许区间'}")
        elif item_status == STATUS_PENDING:
            reasons: List[str] = []
            for detail in details:
                text = str(detail.get("summary", "") or "").strip()
                if text and text not in reasons:
                    reasons.append(text)
            detail_text: str = "；".join(reasons) or "未获取到实际温湿度值或标准要求，未进行判断"
            pending.append(f"环境条件（{file_name}）：{detail_text}")
    if STATUS_FAIL in statuses:
        status: str = STATUS_FAIL
    elif STATUS_PENDING in statuses:
        status = STATUS_PENDING
    elif statuses:
        status = STATUS_PASS
    else:
        status = ""
    return issues, pending, status
def extract_env_items(
    ctx: Context,
    config: RunnableConfig,
    texts: List[str],
    file_names: List[str],
) -> List[Dict[str, Any]]:
    """按文件抽取温湿度实际值与检测依据要求，并完成判定"""
    pairs: List[Tuple[str, str]] = []
    for index, raw in enumerate(texts or []):
        name = file_names[index] if index < len(file_names) else ""
        text = read_doc_text(raw)
        pairs.append((name or f"原始记录{index + 1}", text))

    items: List[Dict[str, Any]] = []
    for index, (name, text) in enumerate(pairs):
        if index >= MAX_FILES:
            items.append(
                pending_item(
                    name,
                    f"原始记录文件数量超过单次审核上限（{MAX_FILES} 份），该文件未进行温湿度审核，需人工确认",
                )
            )
            continue
        if not text.strip():
            items.append(pending_item(name, "原始记录文件未解析出文本内容，未进行温湿度审核，需人工确认"))
            continue
        params: Dict[str, Any] = {"file_name": name, "content": focus_text(text)}
        payload, err = safe_call_review_llm(ctx, config, params)
        if err or not isinstance(payload, dict) or not payload:
            reason = err or "大模型输出格式异常"
            logger.warning("温湿度抽取失败 file=%s err=%s", name, reason)
            items.append(pending_item(name, f"温湿度抽取失败（{reason}），未进行判断，需人工确认"))
            continue
        if not payload.get("file_name"):
            payload["file_name"] = name
        items.append(finalize_item(payload, name))
    return items


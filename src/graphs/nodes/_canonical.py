"""统一字段规范化适配层（Canonical Adapter）。

职责：在「三方抽取完成」与「一致性审核」之间，把 reportData / originRecordData /
entrustData 三套异构字段映射为同一套 canonical 字段，并提供归一化值与三态比对。

设计要点：
1. 抽取层完全不动，映射规则由 assets/canonical_fields.json 单一事实源驱动；
2. 比对使用归一化值（values），展示使用原文值（raw），保证审核报告可读可溯源；
3. 缺侧（该侧本来就不记录该字段）识别为「不参与比对」，不误判为不一致；
4. 判定三态：一致 / 疑似不一致 / 不一致；疑似不一致对外降级为待确认，不直接判不合规。
"""
import difflib
import json
import logging
import os
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from graphs.nodes._audit_utils import first_str, has_content, parse_date

logger = logging.getLogger(__name__)

# 数据来源侧标识
SIDE_REPORT = "report"
SIDE_ORIGIN = "origin"
SIDE_ENTRUST = "entrust"
SIDES: Tuple[str, str, str] = (SIDE_REPORT, SIDE_ORIGIN, SIDE_ENTRUST)

# 侧标识 -> 审核报告展示名（与既有输出保持一致）
SIDE_LABEL: Dict[str, str] = {
    SIDE_REPORT: "报告",
    SIDE_ORIGIN: "原始记录",
    SIDE_ENTRUST: "委托单",
}

# 单维度判定值（对外结构沿用 _crosscheck_utils 约定）
MATCH_SAME = "一致"
MATCH_DIFF = "不一致"
MATCH_PENDING = "待确认"
MATCH_SUSPECT = "疑似不一致"

# 可比性等级
COMPARABLE = "comparable"
DEGRADED = "degraded"
NOT_COMPARABLE = "not_comparable"

# 统一字段注册表候选路径（config/ 目录会被平台按大模型配置校验，故优先 assets/）
_CONFIG_REL_PATHS: Tuple[str, ...] = (
    os.path.join("assets", "canonical_fields.json"),
    os.path.join("config", "mappings", "canonical_fields.json"),
    os.path.join("config", "canonical_fields.json"),
)

# 多值切分分隔符（中英文逗号、顿号、分号、斜杠、竖线、换行）
_SPLIT_RE = re.compile(r"[、,，;；/|\\\n\r]+")

# 名称清洗：去首尾标点、压缩空白
_TAIL_PUNCT_RE = re.compile(r"^[\s\.。:：;；,，、]+|[\s\.。:：;；,，、]+$")

# 标准编号提取（与 _crosscheck_utils.std_code_of 口径一致）
_STD_CODE_RE = re.compile(r"[A-Za-z]{2,}(?:/[A-Za-z])?\s*\d+(?:\.\d+)?\s*[-—–]\s*\d{4}")

# 数值 + 单位（如 35.2MPa / 35.2 兆帕 / ≥35.2MPa）
_MEASURE_RE = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*([A-Za-z%℃Ωμ°]+|兆帕|千牛|牛|毫米|米)?")

# 单位同义归一
_UNIT_ALIAS: Dict[str, str] = {
    "mpa": "MPa",
    "兆帕": "MPa",
    "kn": "kN",
    "千牛": "kN",
    "n": "N",
    "牛": "N",
    "mm": "mm",
    "毫米": "mm",
    "m": "m",
    "米": "m",
    "%": "%",
}

_REGISTRY_CACHE: Optional[Dict[str, Any]] = None


@dataclass
class CanonicalField:
    """单个 canonical 字段的规范化结果"""

    key: str
    label: str
    values: List[str] = field(default_factory=list)   # 归一化后，用于比对
    raw: List[str] = field(default_factory=list)      # 原文，用于展示
    present: bool = False                             # 该侧是否抽到该字段
    precision: str = "unknown"                        # day/month/year/exact/unknown
    source_key: str = ""                              # 命中的源字段名，便于溯源
    comparability: str = COMPARABLE                   # comparable/degraded/not_comparable
    note: str = ""                                    # 降级/不可比原因说明


def _config_path() -> str:
    """解析注册表绝对路径（优先环境变量工作目录，按候选路径依次探测）"""
    root = os.getenv("COZE_WORKSPACE_PATH") or os.getcwd()
    for rel_path in _CONFIG_REL_PATHS:
        candidate: str = os.path.join(root, rel_path)
        if os.path.isfile(candidate):
            return candidate
    return os.path.join(root, _CONFIG_REL_PATHS[0])


def load_registry(force: bool = False) -> Dict[str, Any]:
    """加载字段注册表（带进程内缓存）；文件缺失或非法时返回空注册表，不抛异常"""
    global _REGISTRY_CACHE
    if _REGISTRY_CACHE is not None and not force:
        return _REGISTRY_CACHE
    path = _config_path()
    data: Dict[str, Any] = {}
    try:
        with open(path, "r", encoding="utf-8") as fd:
            loaded = json.load(fd)
        if isinstance(loaded, dict):
            data = loaded
        else:
            logger.warning("canonical_fields.json 结构非法（非对象），按空注册表处理: %s", path)
    except FileNotFoundError:
        logger.warning("未找到字段注册表: %s，一致性审核将按原有别名逻辑降级", path)
    except (ValueError, OSError) as exc:
        logger.warning("字段注册表加载失败: %s（%s）", path, exc)
    _REGISTRY_CACHE = data
    return data


def field_defs() -> Dict[str, Dict[str, Any]]:
    """返回字段定义表（key -> 定义）"""
    fields = load_registry().get("fields")
    return fields if isinstance(fields, dict) else {}


def similarity_thresholds() -> Tuple[float, float]:
    """返回 (一致阈值, 疑似阈值)"""
    cfg = load_registry().get("similarity")
    same = 0.95
    suspect = 0.80
    if isinstance(cfg, dict):
        try:
            same = float(cfg.get("same", same))
            suspect = float(cfg.get("suspect", suspect))
        except (TypeError, ValueError):
            pass
    if suspect > same:
        suspect = same
    return same, suspect


def numeric_tolerances() -> Tuple[float, float]:
    """返回 (相对容差, 绝对容差)"""
    cfg = load_registry().get("numeric")
    rel = 0.005
    abs_tol = 0.1
    if isinstance(cfg, dict):
        try:
            rel = float(cfg.get("defaultRelTol", rel))
            abs_tol = float(cfg.get("defaultAbsTol", abs_tol))
        except (TypeError, ValueError):
            pass
    return rel, abs_tol


def _pick_path(data: Any, path: str) -> List[Any]:
    """按点号路径取值，支持列表自动展开：sample.sampleName / equipment.name"""
    segments: List[str] = [seg for seg in str(path or "").split(".") if seg]
    current: List[Any] = [data]
    for seg in segments:
        nxt: List[Any] = []
        for item in current:
            if isinstance(item, dict) and seg in item:
                nxt.append(item.get(seg))
            elif isinstance(item, list):
                for sub in item:
                    if isinstance(sub, dict) and seg in sub:
                        nxt.append(sub.get(seg))
        current = nxt
        if not current:
            return []
    flattened: List[Any] = []
    for item in current:
        if isinstance(item, list):
            flattened.extend(item)
        else:
            flattened.append(item)
    return flattened


def _to_text(value: Any) -> str:
    """把任意标量/容器归一为可读文本"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        for key in ("name", "value", "text", "label", "code"):
            text = _to_text(value.get(key))
            if text:
                return text
        return ""
    if isinstance(value, (list, tuple, set)):
        texts: List[str] = []
        for item in value:
            text = _to_text(item)
            if text and text not in texts:
                texts.append(text)
        return "、".join(texts)
    return str(value).strip()


def _dedup(values: Sequence[str]) -> List[str]:
    """去空去重保序"""
    result: List[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


# ---------------------------------------------------------------------------
# 归一化器：把各方原文写法收敛为同一种可比形式
# ---------------------------------------------------------------------------

def nfkc(text: str) -> str:
    """全角转半角 + 兼容字符归一（如 ％→%、（）→()）"""
    return unicodedata.normalize("NFKC", str(text or ""))


def normalize_name(text: str) -> str:
    """名称归一：全半角、压缩空白、去首尾标点；保留中文与字母数字大小写原样"""
    cleaned = nfkc(text)
    cleaned = re.sub(r"\s+", "", cleaned)
    cleaned = _TAIL_PUNCT_RE.sub("", cleaned)
    return cleaned


def normalize_id(text: str) -> str:
    """编号归一：全半角、去空白、连字符统一、转大写；不做模糊处理"""
    cleaned = nfkc(text)
    cleaned = re.sub(r"\s+", "", cleaned)
    cleaned = cleaned.replace("—", "-").replace("–", "-").replace("－", "-").replace("_", "-")
    return cleaned.upper()


def normalize_multi(text: str) -> List[str]:
    """把标量多值文本切分为列表（、,，;；/| 换行）"""
    raw = str(text or "")
    if not raw.strip():
        return []
    parts = _SPLIT_RE.split(raw)
    return _dedup([normalize_name(part) for part in parts])


def normalize_date_value(value: str) -> Tuple[str, str]:
    """日期归一：返回 (YYYY-MM-DD 或空串, 精度 day/month/year/unknown)"""
    text = nfkc(value).strip()
    if not text:
        return "", "unknown"
    parsed = parse_date(text)
    if parsed is not None:
        has_day = bool(re.search(r"\d{1,2}\s*[日号]?\s*$", text)) or bool(
            re.search(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", text)
        ) or bool(re.fullmatch(r"\d{8}", text))
        if has_day:
            return parsed.strftime("%Y-%m-%d"), "day"
        if re.search(r"\d{4}\s*[-/.年]\s*\d{1,2}", text):
            return parsed.strftime("%Y-%m"), "month"
        return parsed.strftime("%Y"), "year"
    # 兜底：仅年月 / 仅年
    month_match = re.search(r"(\d{4})\s*[-/.年]\s*(\d{1,2})", text)
    if month_match:
        return f"{int(month_match.group(1)):04d}-{int(month_match.group(2)):02d}", "month"
    year_match = re.search(r"(\d{4})", text)
    if year_match:
        return f"{int(year_match.group(1)):04d}", "year"
    return "", "unknown"


def std_code_of(text: str) -> str:
    """从标准文本中提取标准编号并归一化（GB/T 50081-2019），失败返回原文归一化"""
    raw = nfkc(text)
    matched = _STD_CODE_RE.search(raw)
    if matched:
        return normalize_id(matched.group(0))
    return normalize_id(raw)


def normalize_measure(text: str) -> Tuple[Optional[float], str, str]:
    """解析「数值+单位」：返回 (数值, 归一单位, 原文)；无法解析时数值为 None"""
    raw = nfkc(text).strip()
    matched = _MEASURE_RE.search(raw)
    if not matched:
        return None, "", raw
    try:
        number = float(matched.group(1))
    except (TypeError, ValueError):
        return None, "", raw

    function_match = re.search(r"([<>≤≥±])\s*[-+]?\d", raw)
    prefix = function_match.group(1) if function_match else ""

    unit_raw = (matched.group(2) or "").strip()
    unit = _UNIT_ALIAS.get(unit_raw.lower(), _UNIT_ALIAS.get(unit_raw, unit_raw))
    return number, unit, f"{prefix}{number:g}{unit}"


def normalize_result_rows(value: Any) -> List[str]:
    """把检测结果字段统一为「项目：结果」行列表。

    兼容两种结构：
    - 报告 testData：字符串/多行文本摘要（“抗压强度：35.2MPa”）
    - 原始记录 testResults：[{item, result, sampleNo}]
    """
    rows: List[str] = []
    items = value if isinstance(value, list) else [value]
    for item in items:
        if isinstance(item, dict):
            name = first_str(item.get("item"), item.get("name"), item.get("paramName"))
            result = first_str(item.get("result"), item.get("value"), item.get("testResult"))
            if name and result:
                rows.append(f"{normalize_name(name)}：{result}")
            elif name:
                rows.append(normalize_name(name))
            elif result:
                rows.append(result)
            continue
        text = _to_text(item)
        if not text:
            continue
        for line in re.split(r"[\n\r;；]+", text):
            line = line.strip()
            if line:
                rows.append(normalize_name(line) if "：" not in line else line.replace(" ", ""))
    return _dedup(rows)


def normalize_equipment(value: Any) -> List[str]:
    """仪器设备归一为「名称(编号)」组合键；编号缺失时仅保留名称"""
    rows: List[str] = []
    items = value if isinstance(value, list) else [value]
    for item in items:
        if isinstance(item, dict):
            name = first_str(
                item.get("name"),
                item.get("instrumentName"),
                item.get("instrument_name"),
                item.get("equipmentName"),
            )
            no = first_str(item.get("no"), item.get("code"), item.get("equipmentNo"), item.get("instrumentNo"))
            if name and no:
                rows.append(f"{normalize_name(name)}({normalize_id(no)})")
            elif name:
                rows.append(normalize_name(name))
            elif no:
                rows.append(f"({normalize_id(no)})")
            continue
        text = _to_text(item)
        if text:
            rows.append(normalize_name(text))
    return _dedup(rows)


def normalize_person(value: Any) -> List[str]:
    """人员归一为姓名列表（去空白、去括号内职务说明）"""
    rows: List[str] = []
    items = value if isinstance(value, list) else [value]
    for item in items:
        name = ""
        if isinstance(item, dict):
            name = first_str(
                item.get("testUserName"),
                item.get("name"),
                item.get("userName"),
                item.get("personName"),
            )
        else:
            name = _to_text(item)
        cleaned = re.sub(r"[（(].*?[）)]", "", nfkc(name)).strip()
        cleaned = normalize_name(cleaned)
        if cleaned:
            rows.append(cleaned)
    return _dedup(rows)


def normalize_std_codes(value: Any) -> List[str]:
    """检测依据归一为标准编号列表"""
    codes: List[str] = []
    items = value if isinstance(value, list) else [value]
    for item in items:
        if isinstance(item, dict):
            text = first_str(item.get("code"), item.get("standardCode"), item.get("name"))
        else:
            text = _to_text(item)
        if not text:
            continue
        code = std_code_of(text)
        if code:
            codes.append(code)
    return _dedup(codes)


def _normalize_by_kind(kind: str, raw_text: str, raw_value: Any) -> Tuple[List[str], str]:
    """按 normalizer 类型返回 (归一化值列表, 精度)"""
    if kind == "name":
        value = normalize_name(raw_text)
        return ([value] if value else []), "exact"
    if kind == "id":
        value = normalize_id(raw_text)
        return ([value] if value else []), "exact"
    if kind == "name_list":
        return normalize_multi(raw_text), "exact"
    if kind == "id_list":
        return _dedup([normalize_id(part) for part in normalize_multi(raw_text)]), "exact"
    if kind == "date":
        value, precision = normalize_date_value(raw_text)
        return ([value] if value else []), precision
    if kind == "date_span":
        values: List[str] = []
        precision = "unknown"
        for part in normalize_multi(raw_text) or ([raw_text] if raw_text else []):
            value, part_precision = normalize_date_value(part)
            if value and value not in values:
                values.append(value)
                if part_precision == "day":
                    precision = "day"
                elif part_precision == "month" and precision != "day":
                    precision = "month"
        return values, precision
    if kind == "std_code_list":
        return normalize_std_codes(raw_value if raw_value is not None else raw_text), "exact"
    if kind == "equipment_list":
        return normalize_equipment(raw_value if raw_value is not None else raw_text), "exact"
    if kind == "person_list":
        return normalize_person(raw_value if raw_value is not None else raw_text), "exact"
    if kind == "result":
        return normalize_result_rows(raw_value if raw_value is not None else raw_text), "text"
    value = normalize_name(raw_text)
    return ([value] if value else []), "exact"


# ---------------------------------------------------------------------------
# canonical 记录构建
# ---------------------------------------------------------------------------

def _display_text(value: Any) -> str:
    """构造展示用原文值：结构化对象尽量保留「名称(编号)」「项目：结果」形态"""
    if isinstance(value, dict):
        name = first_str(
            value.get("name"),
            value.get("instrumentName"),
            value.get("instrument_name"),
            value.get("equipmentName"),
            value.get("item"),
            value.get("testUserName"),
            value.get("userName"),
        )
        no = first_str(value.get("no"), value.get("code"), value.get("equipmentNo"), value.get("instrumentNo"))
        result = first_str(value.get("result"), value.get("value"), value.get("testResult"))
        if name and result:
            return f"{name}：{result}"
        if name and no:
            return f"{name}({no})"
        if name:
            return name
    return _to_text(value)


def _first_nonempty(data: Dict[str, Any], paths: Sequence[str]) -> Tuple[List[Any], str]:
    """按候选路径顺序取第一个有内容的字段，返回 (原始值列表, 命中路径)"""
    for path in paths:
        values = _pick_path(data, path)
        nonempty = [value for value in values if has_content(value)]
        if nonempty:
            return nonempty, path
    return [], ""


def to_canonical(side: str, data: Any) -> Dict[str, CanonicalField]:
    """把某一侧的结构化数据映射为 canonical 字段字典（side ∈ report/origin/entrust）"""
    safe: Dict[str, Any] = data if isinstance(data, dict) else {}
    result: Dict[str, CanonicalField] = {}

    for key, definition in field_defs().items():
        if not isinstance(definition, dict):
            continue
        label: str = str(definition.get("label") or key)
        kind: str = str(definition.get("normalizer") or "name")
        comparability: str = str(definition.get("comparability") or COMPARABLE)
        sources = definition.get("sources")
        paths: List[str] = []
        if isinstance(sources, dict) and isinstance(sources.get(side), list):
            paths = [str(item) for item in sources.get(side) if isinstance(item, str)]

        raw_objs, source_key = _first_nonempty(safe, paths)
        raw_texts: List[str] = _dedup([_display_text(value) for value in raw_objs])
        values, precision = _normalize_by_kind(kind, "、".join(raw_texts), raw_objs)
        note: str = ""
        if comparability == NOT_COMPARABLE:
            note = "该侧不记录此字段，不参与比对"
        elif comparability == DEGRADED:
            note = "该字段两侧结构/粒度不同，按降级规则比对"

        result[key] = CanonicalField(
            key=key,
            label=label,
            values=values,
            raw=raw_texts,
            present=bool(values),
            precision=precision,
            source_key=source_key,
            comparability=comparability,
            note=note,
        )
    return result


def get_field(canon: Dict[str, CanonicalField], key: str) -> CanonicalField:
    """取字段记录，缺失时返回空记录（避免散落的 None 判断）"""
    record = canon.get(key) if isinstance(canon, dict) else None
    if isinstance(record, CanonicalField):
        return record
    return CanonicalField(key=key, label=key)


def raw_values(canon: Dict[str, CanonicalField], key: str) -> List[str]:
    """展示值（原文写法）"""
    return list(get_field(canon, key).raw)


def norm_values(canon: Dict[str, CanonicalField], key: str) -> List[str]:
    """比对值（归一化后）"""
    return list(get_field(canon, key).values)


def is_present(canon: Dict[str, CanonicalField], key: str) -> bool:
    """该侧是否抽到该字段"""
    return bool(get_field(canon, key).present)


def unmapped_keys(canon: Dict[str, CanonicalField]) -> List[str]:
    """返回该侧未命中任何源字段的 canonical key（用于暴露抽取漂移/映射漏配）"""
    keys: List[str] = []
    definition_map = field_defs()
    for key, record in canon.items():
        definition = definition_map.get(key)
        if not isinstance(definition, dict):
            continue
        sources = definition.get("sources")
        if not isinstance(sources, dict):
            continue
        if not record.source_key and sources:
            keys.append(key)
    return keys


# ---------------------------------------------------------------------------
# 比对内核：相似度、数值容差、三态判定
# ---------------------------------------------------------------------------

def side_applicable(key: str, side: str) -> bool:
    """该字段在该侧是否有定义来源（无来源表示该侧本就不记录，不参与比对也不计缺失）"""
    definition = field_defs().get(key)
    if not isinstance(definition, dict):
        return False
    sources = definition.get("sources")
    if not isinstance(sources, dict):
        return False
    paths = sources.get(side)
    return isinstance(paths, list) and bool(paths)


def _ratio(a: str, b: str) -> float:
    """字符串相似度（0~1），用于名称类写法差异容忍"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _best_score(value: str, pool: Sequence[str], matcher: str) -> float:
    """单值在候选池中的最佳匹配得分"""
    if not pool:
        return 0.0
    if matcher == "exact":
        return 1.0 if value in pool else 0.0
    return max(_ratio(value, other) for other in pool)


def _match_rate(source: Sequence[str], target: Sequence[str], matcher: str) -> float:
    """source 每个值在 target 中的平均最佳匹配得分"""
    if not source or not target:
        return 0.0
    return sum(_best_score(value, target, matcher) for value in source) / len(source)


def _value_equal(left: str, right: str, rel_tol: float, abs_tol: float) -> bool:
    """结果值比较：能解析数值时按容差比，否则按文本归一化比"""
    left_num, left_unit, _ = normalize_measure(left)
    right_num, right_unit, _ = normalize_measure(right)
    if left_num is None or right_num is None:
        return normalize_name(left) == normalize_name(right)
    if left_unit and right_unit and left_unit != right_unit:
        return False
    diff = abs(left_num - right_num)
    if diff <= abs_tol:
        return True
    base = max(abs(left_num), abs(right_num))
    return base > 0 and (diff / base) <= rel_tol


def _split_result_row(row: str) -> Tuple[str, str]:
    """把「项目：结果」行拆为 (项目归一化名, 结果原文)"""
    text = str(row or "")
    for sep in ("：", ":"):
        if sep in text:
            name, value = text.split(sep, 1)
            return normalize_name(name), value.strip()
    return "", text.strip()


def _compare_result_rows(
    bench: Sequence[str],
    other: Sequence[str],
    rel_tol: float,
    abs_tol: float,
) -> Tuple[str, str]:
    """检测结果专用比对：按项目名对齐后比结果值。

    返回 (matched, summary)；matched 取 一致/不一致/待确认。
    报告侧 testData 常为结果摘要，只对双边都能解析出的项目比对，未覆盖项降级为待确认。
    """
    bench_map: Dict[str, str] = {}
    for row in bench:
        name, value = _split_result_row(row)
        if name and name not in bench_map:
            bench_map[name] = value
    other_map: Dict[str, str] = {}
    for row in other:
        name, value = _split_result_row(row)
        if name and name not in other_map:
            other_map[name] = value

    # 无法按项目对齐（纯文本结果）：退化为整体文本相似度
    if not bench_map or not other_map:
        if not bench or not other:
            return MATCH_PENDING, "检测结果无法按检测项目对齐"
        rate = min(_match_rate(bench, other, "fuzzy"), _match_rate(other, bench, "fuzzy"))
        same_threshold, suspect_threshold = similarity_thresholds()
        if rate >= same_threshold:
            return MATCH_SAME, "检测结果文本一致"
        if rate >= suspect_threshold:
            return MATCH_SUSPECT, "检测结果文本写法存在差异，需人工确认"
        return MATCH_DIFF, "检测结果文本不一致"

    diffs: List[str] = []
    matched_items: List[str] = []
    for name, value in bench_map.items():
        candidates = [(other_name, other_value) for other_name, other_value in other_map.items()]
        if not candidates:
            continue
        best_name, best_value = max(candidates, key=lambda pair: _ratio(name, pair[0]))
        if _ratio(name, best_name) < 0.9:
            continue
        matched_items.append(name)
        if not _value_equal(value, best_value, rel_tol, abs_tol):
            diffs.append(f"{name}（报告 {value} / 对方 {best_value}）")

    if diffs:
        return MATCH_DIFF, "检测结果数值不一致：" + "；".join(diffs[:5])

    if not matched_items:
        return MATCH_PENDING, "检测结果无法按检测项目对齐"

    uncovered_bench = [name for name in bench_map if name not in matched_items]
    uncovered_other = [
        name
        for name in other_map
        if not any(_ratio(name, matched_name) >= 0.9 for matched_name in matched_items)
    ]
    if uncovered_bench or uncovered_other:
        return (
            MATCH_SUSPECT,
            "检测结果覆盖范围不一致（报告未体现项 %s；对方未体现项 %s），需人工确认"
            % (uncovered_bench[:3], uncovered_other[:3]),
        )
    return MATCH_SAME, "检测结果按项目对齐后数值一致"


def _missing_label(side: str) -> str:
    """缺失侧展示文本，与既有审核报告口径一致"""
    return f"无{SIDE_LABEL.get(side, side)}信息"


def compare_canonical_field(
    dimension: str,
    canon_by_side: Dict[str, Dict[str, CanonicalField]],
    key: str,
    *,
    sides: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """按 canonical 字段做三方比对，输出结构与既有 comparisons 完全兼容。

    判定规则：
    - 参与侧少于 2 侧有值 → 待确认（缺侧不误判为不一致）
    - 任意一对不一致 → 不一致
    - 存在疑似差异 → matched=疑似不一致、status=待确认（不直接判不合规）
    - 全部一致 → 一致
    """
    side_list: List[str] = list(sides) if sides else list(SIDES)
    definition = field_defs().get(key) if isinstance(field_defs().get(key), dict) else {}
    label: str = str(definition.get("label") or dimension)
    matcher: str = str(definition.get("matcher") or "fuzzy")
    rel_tol, abs_tol = numeric_tolerances()

    records: Dict[str, CanonicalField] = {
        side: get_field(canon_by_side.get(side, {}), key) for side in side_list
    }

    # 展示值：原文写法；缺省侧给出「无XX信息」
    display: Dict[str, Any] = {}
    for side in side_list:
        raw = records[side].raw
        display[side] = raw if raw else _missing_label(side)

    # 参与比对的侧：该侧有定义来源、取到值、且字段本身可比
    active: List[str] = []
    skip_reason: List[str] = []
    for side in side_list:
        record = records[side]
        if not side_applicable(key, side):
            continue
        if record.comparability == NOT_COMPARABLE and record.present:
            skip_reason.append(f"{SIDE_LABEL.get(side, side)}侧不提供可比字段")
            continue
        if record.present:
            active.append(side)

    def _payload(matched: str, status: str, summary: str) -> Dict[str, Any]:
        return {
            "dimension": dimension,
            "matched": matched,
            "orgValue": display.get(SIDE_ORIGIN, _missing_label(SIDE_ORIGIN)),
            "rptValue": display.get(SIDE_REPORT, _missing_label(SIDE_REPORT)),
            "entrustValue": display.get(SIDE_ENTRUST, _missing_label(SIDE_ENTRUST)),
            "status": status,
            "summary": summary,
            "fieldKey": key,
            "sourceKeys": {side: records[side].source_key for side in side_list},
            "normalized": {side: records[side].values for side in side_list},
        }

    if len(active) < 2:
        if not active:
            return _payload(MATCH_PENDING, MATCH_PENDING, f"{label}三方均未提取到，无法比对")
        only = active[0]
        missing = [
            SIDE_LABEL.get(side, side)
            for side in side_list
            if side_applicable(key, side) and side not in active
        ]
        return _payload(
            MATCH_PENDING,
            MATCH_PENDING,
            f"仅{SIDE_LABEL.get(only, only)}侧提取到{label}，{('、'.join(missing) + '侧未提取到') if missing else '其余侧无对应字段'}，无法完成一致性比对",
        )

    bench_side: str = SIDE_REPORT if SIDE_REPORT in active else active[0]
    bench_values: List[str] = records[bench_side].values

    diff_notes: List[str] = []
    suspect_notes: List[str] = []
    same_notes: List[str] = []

    for side in active:
        if side == bench_side:
            continue
        other_values: List[str] = records[side].values
        side_label: str = SIDE_LABEL.get(side, side)
        bench_label: str = SIDE_LABEL.get(bench_side, bench_side)

        if matcher == "result":
            matched, summary = _compare_result_rows(bench_values, other_values, rel_tol, abs_tol)
            note = f"{bench_label} vs {side_label}：{summary}"
            if matched == MATCH_DIFF:
                diff_notes.append(note)
            elif matched == MATCH_SUSPECT:
                suspect_notes.append(note)
            elif matched == MATCH_SAME:
                same_notes.append(note)
            continue

        forward = _match_rate(bench_values, other_values, matcher)
        backward = _match_rate(other_values, bench_values, matcher)
        # subset：基准侧（报告）允许比对方更全（如报告含审核/批准人，原始记录只列检测人）
        score = backward if matcher == "subset" else min(forward, backward)
        same_threshold, suspect_threshold = similarity_thresholds()

        if score >= same_threshold:
            same_notes.append(f"{bench_label}与{side_label}{label}一致")
        elif score >= suspect_threshold:
            suspect_notes.append(
                f"{bench_label} {records[bench_side].raw} 与{side_label} {records[side].raw} 疑似不一致（相似度 {score:.2f}，写法差异需人工确认）"
            )
        else:
            diff_notes.append(
                f"{bench_label} {records[bench_side].raw} 与{side_label} {records[side].raw} 不一致"
            )

    if skip_reason:
        same_notes.append("；".join(_dedup(skip_reason)))

    if diff_notes:
        return _payload(MATCH_DIFF, MATCH_DIFF, "；".join(diff_notes))
    if suspect_notes:
        return _payload(MATCH_SUSPECT, MATCH_PENDING, "；".join(suspect_notes))
    summary = f"{label}各方一致" if not same_notes else "；".join(same_notes)
    return _payload(MATCH_SAME, MATCH_SAME, summary)


def compare_canonical_fields(
    canon_by_side: Dict[str, Dict[str, CanonicalField]],
    dimensions: Sequence[Tuple[str, str]],
) -> List[Dict[str, Any]]:
    """批量比对：dimensions 为 (展示维度名, canonical key) 序列"""
    results: List[Dict[str, Any]] = []
    for dimension, key in dimensions:
        results.append(compare_canonical_field(dimension, canon_by_side, key))
    return results


def _first_date(canon_by_side: Dict[str, Dict[str, CanonicalField]], key: str, sides: Sequence[str]) -> str:
    """按侧优先级取第一个日期归一值；date_span 场景取最晚日期（更严格）"""
    for side in sides:
        values = get_field(canon_by_side.get(side, {}), key).values
        if values:
            return max(values) if len(values) > 1 else values[0]
    return ""


def _first_date_raw(canon_by_side: Dict[str, Dict[str, CanonicalField]], key: str, sides: Sequence[str]) -> List[str]:
    """按侧优先级取日期原文（用于审核报告展示）"""
    for side in sides:
        raw = get_field(canon_by_side.get(side, {}), key).raw
        if raw:
            return raw
    return []


def _date_order_error(early: str, late: str) -> bool:
    """判断 early 是否晚于 late（兼容 YYYY-MM 与 YYYY-MM-DD 混比）"""
    if not early or not late:
        return False
    if len(early) == 7 or len(late) == 7:
        return early[:7] > late[:7]
    return early > late


def compare_date_logic(
    canon_by_side: Dict[str, Dict[str, CanonicalField]],
    dimension: str = "日期",
) -> Dict[str, Any]:
    """日期一致性与逻辑比对：委托日期 ≤ 试验日期 ≤ 报告签发日期。

    取值口径统一：委托日期（委托单优先，报告兜底）、试验日期（原始记录优先，报告兜底）、
    签发日期（报告）。缺任一侧可比日期时降级为待确认，不判不一致。
    """
    entrust_date = _first_date(canon_by_side, "entrust_date", [SIDE_ENTRUST, SIDE_REPORT])
    org_test_date = _first_date(canon_by_side, "test_date", [SIDE_ORIGIN, SIDE_REPORT])
    report_date = _first_date(canon_by_side, "issue_date", [SIDE_REPORT])

    entrust_raw = _first_date_raw(canon_by_side, "entrust_date", [SIDE_ENTRUST, SIDE_REPORT])
    org_raw = _first_date_raw(canon_by_side, "test_date", [SIDE_ORIGIN, SIDE_REPORT])
    report_raw = _first_date_raw(canon_by_side, "issue_date", [SIDE_REPORT])

    entrust_show: Any = entrust_raw if entrust_raw else _missing_label(SIDE_ENTRUST)
    org_show: Any = org_raw if org_raw else _missing_label(SIDE_ORIGIN)
    report_show: Any = report_raw if report_raw else _missing_label(SIDE_REPORT)

    logic_errors: List[str] = []
    if _date_order_error(entrust_date, org_test_date):
        logic_errors.append(f"委托日期 {entrust_date} 晚于试验日期 {org_test_date}")
    if _date_order_error(entrust_date, report_date):
        logic_errors.append(f"委托日期 {entrust_date} 晚于报告签发日期 {report_date}")
    if _date_order_error(org_test_date, report_date):
        logic_errors.append(f"试验日期 {org_test_date} 晚于报告签发日期 {report_date}")

    if logic_errors:
        return {
            "dimension": dimension,
            "matched": MATCH_DIFF,
            "orgValue": org_show,
            "rptValue": report_show,
            "entrustValue": entrust_show,
            "status": MATCH_DIFF,
            "summary": "；".join(logic_errors) + "，日期逻辑不成立",
            "fieldKey": "date_logic",
            "sourceKeys": {},
            "normalized": {
                SIDE_REPORT: [report_date] if report_date else [],
                SIDE_ORIGIN: [org_test_date] if org_test_date else [],
                SIDE_ENTRUST: [entrust_date] if entrust_date else [],
            },
        }

    if entrust_date and report_date:
        return {
            "dimension": dimension,
            "matched": MATCH_SAME,
            "orgValue": org_show,
            "rptValue": report_show,
            "entrustValue": entrust_show,
            "status": MATCH_SAME,
            "summary": f"委托日期 {entrust_date} 不晚于报告签发日期 {report_date}，日期逻辑成立",
            "fieldKey": "date_logic",
            "sourceKeys": {},
            "normalized": {
                SIDE_REPORT: [report_date] if report_date else [],
                SIDE_ORIGIN: [org_test_date] if org_test_date else [],
                SIDE_ENTRUST: [entrust_date] if entrust_date else [],
            },
        }

    missing: List[str] = []
    if not entrust_date:
        missing.append("委托日期")
    if not report_date:
        missing.append("报告签发日期")
    return {
        "dimension": dimension,
        "matched": MATCH_PENDING,
        "orgValue": org_show,
        "rptValue": report_show,
        "entrustValue": entrust_show,
        "status": MATCH_PENDING,
        "summary": f"缺少{'、'.join(missing) or '可比日期'}，无法完成日期逻辑比对",
        "fieldKey": "date_logic",
        "sourceKeys": {},
        "normalized": {
            SIDE_REPORT: [report_date] if report_date else [],
            SIDE_ORIGIN: [org_test_date] if org_test_date else [],
            SIDE_ENTRUST: [entrust_date] if entrust_date else [],
        },
    }

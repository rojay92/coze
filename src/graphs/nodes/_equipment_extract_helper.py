"""原始记录仪器清单抽取公共辅助：正则优先抽取、编号归一与清单合并"""
import re
from typing import Any, Dict, List, Tuple

# 仪器字段锚点：兼容"主要仪器设备名称及编号"在 OCR 中出现的空格/换行/缺字变体
_ANCHOR = re.compile(r"主\s*要\s*仪\s*器\s*设\s*备\s*名?\s*称?\s*及?\s*编?\s*号?")
# 仪器编号：ZDJC 前缀 + 若干连字符分段（支持 ZDJC-1999 / ZDJC-IV-FJ0368 / ZDJC-2020-TP0033）
_CODE = re.compile(r"ZDJC(?:[-\u2010-\u2015]?[A-Z0-9]{1,6}){1,5}")
# "仪器编号" 单元格锚点（表格形式：仪器型号|ZBL-S260|仪器编号|ZDJC-1999）
_CODE_CELL = re.compile(r"仪\s*器\s*编\s*号\s*[|:：\s]*([A-Za-z0-9\-\u2010-\u2015]{4,25})")
# 多仪器分隔符
_SEP = re.compile(r"[、，,;；]")
# 字段截断词（避免把后续字段内容当作仪器名）
_STOPS = ("序号", "检测日期", "混凝土类型", "实测", "构件名称", "测点", "附加声明")


def normalize_code(code: str) -> str:
    """规范化编号：统一各类连字符为 ASCII 连字符，去除空白；占位符（/ — 无）视为无编号

    报告表格里「地质锤」这类仪器的唯一性编号常写成「/」，它不是真实编号，
    若原样进 equipmentCodes 会拿去 LIMS 查一个不存在的台账而误判「查无此仪器」。
    """
    if not code:
        return ""
    out = re.sub(r"[\u2010-\u2015]", "-", code)
    out = re.sub(r"\s+", "", out)
    out = out.strip()
    if re.fullmatch(r"[/\\／\-—–－_.。、]*", out) or out.lower() in {"无", "暂无", "未提供", "n/a", "na", "nil"}:
        return ""
    return out


def strip_dangling_brackets(raw: str) -> str:
    """去掉名称首尾不成对的括号，成对的括注保留

    原文「电脑全自动水泥抗折抗压试验机（ZDJC-4376）」按编号切段后，名称尾部会残留
    一个孤立的左括号「（」；该字符若被当作名称的一部分，下游拼「名称（编号）」时会出现
    「…试验机（（ZDJC-4376）」并被一致性比对判成名称不同（误报）。此处只处理孤立括号，
    「压力试验机（数显）」这类成对括注不受影响。
    """
    text: str = str(raw or "").strip()
    while text:
        left: int = text.count("（") + text.count("(")
        right: int = text.count("）") + text.count(")")
        # 尾部孤立左括号 / 尾部多余右括号
        if text[-1] in ("（", "(") or (text[-1] in ("）", ")") and right > left):
            text = text[:-1].rstrip()
            continue
        # 首部孤立右括号 / 首部多余左括号
        if text[0] in ("）", ")") or (text[0] in ("（", "(") and left > right):
            text = text[1:].lstrip()
            continue
        break
    return text


def clean_name(raw: str) -> str:
    """清理仪器名称：去除分隔符、前置非中文字符、尾部字段标签（如"编号"）与孤立括号"""
    name = raw.strip(" :：|-")
    name = re.sub(r"^[^\u4e00-\u9fa5]+", "", name)
    # 去掉名称尾部残留的字段标签（"混凝土回弹仪 编号" → "混凝土回弹仪"）
    name = re.sub(r"\s*(?:仪器编号|设备编号|仪器名称|设备名称|型号|编号|名称)\s*$", "", name)
    # 去掉按编号切段后残留在名称首尾的孤立括号（"试验机（" → "试验机"）
    name = strip_dangling_brackets(name)
    return name.strip(" :：|-")


def regex_extract(text: str) -> List[Tuple[str, str]]:
    """正则抽取 (仪器名称, 仪器编号) 对，覆盖锚点段落与表格单元格两种形态"""
    pairs: List[Tuple[str, str]] = []
    if not text:
        return pairs

    # 形态 1：以"主要仪器设备名称及编号"为锚点，向右取窗口
    for m in _ANCHOR.finditer(text):
        window = text[m.end(): m.end() + 140].replace("\n", " ").replace("|", " ")
        window = re.sub(r"\s+", " ", window).strip()
        for stop in _STOPS:
            idx = window.find(stop)
            if idx > 0:
                window = window[:idx]
        for seg in _SEP.split(window):
            seg = seg.strip()
            cm = _CODE.search(seg)
            if not cm:
                continue
            name = clean_name(seg[: cm.start()])
            pairs.append((name, cm.group(0)))

    # 形态 2：表格单元格 "仪器编号|ZDJC-1999"
    for m in _CODE_CELL.finditer(text):
        val = normalize_code(m.group(1))
        if val.startswith("ZDJC"):
            pairs.append(("", val))

    return pairs


def dedup_pairs(pairs: List[Tuple[str, str]]) -> List[Dict[str, str]]:
    """按编号去重合并，优先保留有名称的记录，保持首次出现顺序"""
    merged: Dict[str, str] = {}
    order: List[str] = []
    for name, code in pairs:
        norm_code = normalize_code(code)
        if not norm_code:
            continue
        if norm_code not in merged:
            merged[norm_code] = name
            order.append(norm_code)
        elif not merged[norm_code] and name:
            merged[norm_code] = name
    return [{"name": merged[c], "no": c} for c in order]


def _norm_name(name: str) -> str:
    """名称归一：去空白、统一大小写与括号，仅用于去重键"""
    text = str(name or "").strip().upper()
    text = text.replace("（", "(").replace("）", ")")
    return "".join(ch for ch in text if not ch.isspace())


def _pick(item: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    """按候选键取首个非空字符串"""
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)):
            return str(value)
    return ""


def merge_equipment(
    regex_items: List[Dict[str, str]], model_items: List[Any]
) -> List[Dict[str, str]]:
    """合并正则先验与模型抽取的仪器清单，按编号（无编号按名称）去重，仅保留 name/no

    正则结果优先：同一编号以正则名称为准，模型仅补全空名称、追加先验之外的仪器；
    型号、检定日期、有效期、证书编号等属性一律不进入输出。
    """
    merged: Dict[str, Dict[str, str]] = {}
    order: List[str] = []

    def add(raw: Any) -> None:
        if not isinstance(raw, dict):
            return
        code = normalize_code(_pick(raw, ("no", "equipmentNo", "instrument_id", "编号")))
        name = strip_dangling_brackets(_pick(raw, ("name", "equipmentName", "instrument_name", "名称")))
        if not code and not name:
            return
        key = f"no:{code}" if code else f"name:{_norm_name(name)}"
        if key not in merged:
            merged[key] = {"name": name, "no": code}
            order.append(key)
            return
        current = merged[key]
        if not current.get("name") and name:
            current["name"] = name

    for item in regex_items:
        add(item)
    for item in model_items:
        add(item)
    return [merged[k] for k in order]


def to_equipment_codes(items: List[Dict[str, str]]) -> List[str]:
    """提取有序去重的仪器编号列表（无编号项不进入 LIMS 查询清单）"""
    codes: List[str] = []
    seen: set[str] = set()
    for item in items:
        code = normalize_code(str(item.get("no") or ""))
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


_NAME_PLACEHOLDER_RE = re.compile(r"^(?:无|未提供|暂无|不详|—|-|/|／|\\)+$")


def _is_placeholder_name(name: str) -> bool:
    """名称是占位符（无 / 未提供 / 横线等）时不作为仪器名称保留"""
    text = (name or "").strip()
    return bool(_NAME_PLACEHOLDER_RE.match(text))


def to_equipment_list(items: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """整理为下游汇聚节点使用的仪器清单明细

    有编号项按编号去重保序；无编号项（如「地质锤」编号为 `/`）按名称去重后保留，
    no 置空串，供仪器有效性审核出「无编号」提示行；LIMS 查询编号仍由
    to_equipment_codes 过滤，不受影响。
    """
    out: List[Dict[str, str]] = []
    seen_codes: set[str] = set()
    seen_names: set[str] = set()
    for item in items:
        name: str = str(item.get("name") or "").strip()
        code: str = normalize_code(str(item.get("no") or ""))
        if code:
            if code in seen_codes:
                continue
            seen_codes.add(code)
            out.append({"name": name, "no": code})
            continue
        if not name or _is_placeholder_name(name):
            continue
        name_key: str = _norm_name(name)
        if not name_key or name_key in seen_names:
            continue
        seen_names.add(name_key)
        out.append({"name": name, "no": ""})
    return out


def prior_text(items: List[Dict[str, str]]) -> str:
    """正则先验清单的可读文本，供提示词模板注入；为空时给出明确说明"""
    if not items:
        return "无（正则未抽到仪器，请完全依据原文抽取）"
    lines: List[str] = []
    for idx, item in enumerate(items, start=1):
        lines.append(
            f"{idx}. 仪器编号：{item.get('no') or '未提供'}；名称：{item.get('name') or '未提供'}"
        )
    return "\n".join(lines)

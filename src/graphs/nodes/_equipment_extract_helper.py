"""原始记录仪器清单抽取公共辅助：正则优先抽取、编号归一与清单合并"""
import re
from typing import Any, Dict, List, Tuple

# 仪器字段锚点：兼容"主要仪器设备名称及编号"/"主检仪器设备"在 OCR 中出现的空格/换行/缺字变体
# （报告与原始记录的仪器清单标题两种写法都有，只认"主要"会让"主检仪器设备"整段漏抽）
_ANCHOR = re.compile(r"主\s*(?:要|检)\s*仪\s*器\s*设\s*备\s*名?\s*称?\s*及?\s*编?\s*号?")
# 仪器编号：ZDJC 前缀 + 若干连字符分段（支持 ZDJC-1999 / ZDJC-IV-FJ0368 / ZDJC-2020-TP0033）
_CODE = re.compile(r"ZDJC(?:[-\u2010-\u2015]?[A-Z0-9]{1,6}){1,5}")
# 段落式仪器清单：名称与括号编号配对（"电热鼓风恒温干燥箱(ZDJC-4579)、标准恒温水浴（ZDJC-4673）"）
# 段落形态没有表格网格也没有换行分隔，只能按括号配对独立抽取
_PAREN_PAIR = re.compile(
    r"(?P<name>[A-Za-z0-9]{0,8}[\u4e00-\u9fa5][\u4e00-\u9fa5A-Za-z0-9（）()·\-]{0,38}?)"
    r"\s*[（(]\s*(?P<code>ZDJC(?:[-\u2010-\u2015]?[A-Za-z0-9]{1,6}){1,5})\s*[)）]",
    re.IGNORECASE,
)
# "仪器编号" 单元格锚点（表格形式：仪器型号|ZBL-S260|仪器编号|ZDJC-1999）
_CODE_CELL = re.compile(r"仪\s*器\s*编\s*号\s*[|:：\s]*([A-Za-z0-9\-\u2010-\u2015]{4,25})")
# 多仪器分隔符
_SEP = re.compile(r"[、，,;；]")
# 字段截断词（避免把后续字段内容当作仪器名）
_STOPS = ("序号", "检测日期", "混凝土类型", "实测", "构件名称", "测点", "附加声明")
# 栏目标签残片：「主要仪器设备名称及编号」被 PDF 文本层按基线拆行后剩下的碎片
# （与 _origin_table_helper._RESIDUAL_LABELS 同源；本模块独立定义，避免与表格还原模块互相导入）
# 这些碎片出现在仪器名前缀里会让下游「名称（编号）」比对出现「称及编号 水泥胶砂搅拌机」这类脏名
_RESIDUAL_LABELS: Tuple[str, ...] = (
    # 仪器清单标题本身（「1.4 主检仪器设备」折行后可能与首台仪器名连成一串）
    "主要仪器设备名称及编号",
    "主检仪器设备名称及编号",
    "主要仪器设备",
    "主检仪器设备",
    "仪器设备名称及编号",
    "名称及编号",
    "称及编号",
    "称及名称",
    "及编号",
    "名称及",
    "称及",
)
# 残片两侧可能存在的分隔符（冒号、竖线、折线、顿号等）
_RESIDUAL_TRIM: str = " \t:：|-—–－、,，;；"
# 台账栏位名（非仪器本体名称）：「厂名/产地」「品种标、号/规格」这类复合栏位名被版式还原成
# 名称后，会带着空编号流到 LIMS 查询，变成无意义的「待确认」明细，这里按「整串只由栏位词拼接」拦截
_LABEL_ONLY = re.compile(
    r"^(?:(?:"
    r"厂名|厂址|厂家|生产厂|生产厂家|制造厂|制造厂家|制造商|产地|国别|国别产地"
    r"|品种|品种标|品种标号|标号|牌号|号|规格|规格型号|型号|型号规格|名称"
    r"|仪器|设备|仪器设备|仪器名称|设备名称|编号|唯一性编号|管理编号|资产编号|出厂编号"
    r"|检测日期|检验日期|检定日期|试验日期|检定有效期|有效期|结论|说明|备注|数量|单位|序号"
    r")[\/／、,，·\s]*)+$"
)


def is_field_label(name: str) -> bool:
    """判断名称是否为台账栏位名（非仪器本体名称）"""
    text: str = re.sub(r"\s+", "", str(name or ""))
    if not text:
        return True
    return bool(_LABEL_ONLY.match(text))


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


def _strip_leading_residual(name: str) -> str:
    """剥离名称头部的栏目标签残片（「称及编号 水泥胶砂搅拌机」→「水泥胶砂搅拌机」）

    PDF 文本层把「主要仪器设备名称及编号」拆成「主要仪器设备」+「称及编号」后，锚点正则
    只能吃到「主要仪器设备」，向右窗口正好从残片开始；残片一旦并入名称，下游拼
    「名称（编号）」就会与报告侧不一致（误报），这里做确定性剥离，支持连续残片。
    """
    text: str = str(name or "").strip().strip(_RESIDUAL_TRIM)
    changed: bool = True
    while changed:
        changed = False
        for label in _RESIDUAL_LABELS:
            if text.startswith(label):
                text = text[len(label):].lstrip(_RESIDUAL_TRIM)
                changed = True
                break
    return text


def _has_residual_label(name: str) -> bool:
    """名称头部是否残留栏目标签残片（用于判断先验名是否为脏名）"""
    text: str = str(name or "").strip().strip(_RESIDUAL_TRIM)
    return any(text.startswith(label) for label in _RESIDUAL_LABELS)


def clean_name(raw: str) -> str:
    """清理仪器名称：剥离头部栏目标签残片、去除分隔符、前置非中文字符、尾部字段标签（如"编号"）与孤立括号"""
    name: str = str(raw or "").strip(" :：|-")
    # 去掉名称头部残留的栏目标签残片（"称及编号 水泥胶砂搅拌机" → "水泥胶砂搅拌机"）
    name = _strip_leading_residual(name)
    # 只去首部的标点/符号残留，保留「20kN微机控制电子万能试验机」这类字母数字前缀，
    # 否则报告侧与原始记录侧同一台仪器的名称会对不上，一致性审核会误判「名称不一致」
    name = re.sub(r"^[^0-9A-Za-z\u4e00-\u9fa5]+", "", name)
    # PDF 折行处常插入空格（「标准恒温水 浴」）：中文字符之间的空白一律去掉，避免同名仪器被拆成两台
    name = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", name)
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

    # 形态 1：以"主要仪器设备名称及编号/主检仪器设备"为锚点，向右取窗口
    for m in _ANCHOR.finditer(text):
        window = text[m.end(): m.end() + 140].replace("\n", " ").replace("|", " ")
        window = re.sub(r"\s+", " ", window).strip()
        # 锚点只吃到「主要仪器设备」时，窗口开头是「称及编号」这类栏目标签残片；
        # 残片也可能夹在仪器列表中间（同栏折行），统一剔除：既不并入名称，也不截断后续仪器
        window = _strip_leading_residual(window)
        for label in _RESIDUAL_LABELS:
            window = window.replace(label, " ")
        window = re.sub(r"\s+", " ", window).strip()
        for stop in _STOPS:
            idx = window.find(stop)
            if idx > 0:
                window = window[:idx]
        segments: List[str] = _SEP.split(window)
        # 窗口是被硬截断的：最后一段必然是「…和机（ZDJC-4678」这种半截记录，
        # 用它会产生残缺名称与残缺编号（如 ZDJC-4），整段丢弃，由形态 3 完整配对兜底
        if len(segments) > 1 and m.end() + 140 < len(text):
            segments = segments[:-1]
        for seg in segments:
            seg = seg.strip()
            cm = _CODE.search(seg)
            if not cm:
                continue
            name = clean_name(seg[: cm.start()])
            pairs.append((name, cm.group(0)))

    # 形态 3：段落式清单「名称（编号）、名称（编号）…」按括号配对逐台拆分
    # 报告常把整批仪器写成一段顿号长文（无表格网格、无换行分隔），
    # 形态 1 只吃锚点后 140 字窗口，装不下整段，这里对全文做配对抽取兜底。
    # 先把「中文换行中文」的折行拼回去（「…电子万能\n试验机（ZDJC-4690）」），否则名称只剩「试验机」
    flattened: str = re.sub(r"(?<=[\u4e00-\u9fa5])[ \t]*\n[ \t]*(?=[\u4e00-\u9fa5（(])", "", text)
    for m in _PAREN_PAIR.finditer(flattened):
        name = clean_name(_strip_leading_residual(m.group("name")))
        pairs.append((name, m.group("code")))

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
        elif name and merged[norm_code] and name != merged[norm_code]:
            # 同一编号出现两版名称：窗口截断产生的残名（「试验机」）与完整名（「20kN微机控制电子万能试验机」）
            # 互为后缀时取更长的那一版，避免残名被下游拼成「试验机（ZDJC-4690）」
            current: str = merged[norm_code]
            if (current.endswith(name) or name.endswith(current)) and len(name) > len(current):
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
        # 两侧来源（正则先验 / 模型）统一剥离头部栏目标签残片，保证出口名称干净
        name = strip_dangling_brackets(
            _strip_leading_residual(_pick(raw, ("name", "equipmentName", "instrument_name", "名称")))
        )
        if not code and not name:
            return
        # 无编号的栏位名不是仪器（「厂名/产地」「品种标、号/规格」）：直接丢弃；
        # 有编号但名称是栏位名的，只保留编号，避免下游拼出「厂名/产地（ZDJC-xxxx）」
        if is_field_label(name):
            name = ""
            if not code:
                return
        key = f"no:{code}" if code else f"name:{_norm_name(name)}"
        if key not in merged:
            merged[key] = {"name": name, "no": code}
            order.append(key)
            return
        current = merged[key]
        current_name: str = str(current.get("name") or "")
        if not current_name and name:
            current["name"] = name
        elif name and _has_residual_label(current_name) and not _has_residual_label(name):
            # 先验名带栏目标签残片（脏名）时，用模型给出的干净名称覆盖，避免一致性审核误报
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

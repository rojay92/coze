"""检测依据 / 判定依据 的提取与一致性比对工具。

供「标准规范审核（报告）」节点与「审核结果网页展示」节点共用，保证两侧口径一致：
- 检测依据：报告正文「检测依据」章节原文 + 结构化 detectionStandards 兜底（仅陈列）；
- 判定依据：结构化 judgStandards 优先，正文「判定依据/评定依据/验收依据…」标签行正则兜底；
- 一致性：标准编号集合比对为主，文本归一化比对为辅。
"""
import re
from typing import Any, Dict, List, Tuple

# 标准编号（含年代号），如 GB 50204-2015 / JGJ/T 23-2011 / JT/T 523-2022
# 说明：标准前缀繁多（GB、GBZ、GBJ、JGJ、JTG、JTS、JT、CJJ、CECS、TB、SL、DL、HG、SN、DB、ISO…），
# 用白名单枚举迟早会漏（例如漏掉 JT 类交通行业标准），一旦漏识别，两侧编号集合会"假相等"，
# 把「一侧多一条标准」误判成一致。故改为通用「2-6 位字母前缀 + 可选 /T」，并要求带 4 位年代号压误匹配。
# 编号内部允许空白，兼容 PDF 折行/断字（如「523-2 022」）。
STD_CODE_RE = re.compile(
    r"([A-Za-z]{2,6}(?:\s*/\s*[A-Za-z]{1,3})?\s*\d+(?:\.\d+)*\s*[-—–－]\s*\d(?:\s*\d){3})"
)

# 「检测依据」章节：标题行最大长度，避免把整段正文当标题
BASIS_HEADING_MAX_LEN = 40
# 标准编号前的《标准名称》（如《建筑结构检测技术标准》GB/T 50344-2019）
NAME_BEFORE_RE = re.compile(r"(《[^》]{2,60}》)\s*[（(]?\s*$")
# 章节终止：遇到下一个章节标题/其它字段即停止
BASIS_STOP_RE = re.compile(
    r"^(检测类别|检测项目|检测参数|样品|委托|报告编号|检测日期|判定依据|评定依据|"
    r"一、|二、|三、|四、|五、|1\.|2\.|3\.)"
)

# 判定依据标签词（不含「检测依据」，避免把检测标准误当判定依据）
JUDG_LABELS: Tuple[str, ...] = (
    "判定依据",
    "评定依据",
    "验评依据",
    "验收依据",
    "判定标准",
    "评定标准",
    "合格标准",
    "评价标准",
)

# 标签值截断：遇到其它字段标签即停止
JUDG_CUT_RE = re.compile(
    r"(检测依据|检测类别|检测项目|检测参数|样品编号|报告编号|委托编号|检测日期|"
    r"记录编号|页码|备注|一、|二、|三、)"
)

# 结构化判定依据的字段别名
CODE_KEYS: Tuple[str, ...] = ("code", "codeNo", "stdCode", "编号", "标准编号", "standard_code")
NAME_KEYS: Tuple[str, ...] = ("name", "stdName", "标准名称", "name_cn", "title")

MAX_BASIS_ITEMS = 20

# 判定依据折行续接：上一行以这些分隔符结尾时，认为依据未写完，继续取下一行（最多 3 行）
WRAP_TAIL_CHARS: Tuple[str, ...] = ("、", "，", ",", "；", ";", "/", "及", "和")
MAX_WRAP_LINES = 3

# 「判定依据」栏位值为以下占位符时，业务口径视为「没有判定依据」，不参与一致性比对
JUDG_PLACEHOLDERS: Tuple[str, ...] = ("/", "\\", "／", "＼")

# 判定依据栏位状态（决定该字段能否参与一致性比对）
JUDG_STATE_VALUE: str = "value"  # 栏位存在且有值
JUDG_STATE_EMPTY: str = "empty"  # 栏位存在但值为空（空白），业务口径视为「有」，判不一致
JUDG_STATE_ABSENT: str = "absent"  # 无该栏位，或栏值为「/」等占位符，业务口径视为「没有」，不比对


def normalize_code(code: str) -> str:
    """标准编号归一：去空格、统一连接符、大写"""
    text = str(code or "").upper().replace(" ", "")
    return text.replace("—", "-").replace("–", "-").replace("－", "-").replace("_", "-")


def display_code(code: str) -> str:
    """展示用标准编号：在「前缀」与「数字」之间补一个空格（GB/T50107-2010 → GB/T 50107-2010）"""
    text: str = str(code or "").strip()
    matched = re.match(r"^([A-Za-z]+(?:/[A-Za-z]+)?)\s*(\d.*)$", text)
    if matched:
        return f"{matched.group(1).upper()} {re.sub(r'\s+', '', matched.group(2))}"
    return text


def extract_std_codes(text: str) -> List[str]:
    """抽取文本中的标准编号（去重保序）"""
    codes: List[str] = []
    for match in STD_CODE_RE.finditer(text or ""):
        code = normalize_code(match.group(0))
        if code and code not in codes:
            codes.append(code)
    return codes


def normalize_basis_text(text: str) -> str:
    """判定依据文本归一化：去空白/书名号/标点，用于文本一致性比对"""
    content = str(text or "")
    content = content.replace("《", "").replace("》", "")
    content = re.sub(r"[\s\u3000]+", "", content)
    content = re.sub(r"[（）()\[\]【】,，;；。.:：、·\-—–－/]", "", content)
    return content.upper()


def _join_unique(items: List[str]) -> str:
    """去空白、去重、保序后以「；」连接"""
    result: List[str] = []
    for item in items:
        text = re.sub(r"\s+", " ", str(item or "").strip())
        if text and text not in result:
            result.append(text)
        if len(result) >= MAX_BASIS_ITEMS:
            break
    return "；".join(result)


def basis_from_text(report_text: str) -> List[str]:
    """从正文「检测依据」章节按原文抽取标准条目（含编号），不推断不补全"""
    if not report_text:
        return []
    items: List[str] = []
    in_section: bool = False
    for raw_line in report_text.splitlines():
        line: str = raw_line.strip()
        if not line:
            continue
        compact: str = line.replace(" ", "")
        if not in_section:
            if (
                "检测依据" in compact
                and len(compact) <= BASIS_HEADING_MAX_LEN
                and "…" not in line
                and "..." not in line
            ):
                in_section = True
            continue
        if BASIS_STOP_RE.match(compact):
            break
        match = STD_CODE_RE.search(line)
        if not match:
            continue
        text: str = re.sub(r"\s+", " ", match.group(0).strip())
        # 编号前若有《标准名称》，一并保留，便于人工核对
        head_name = NAME_BEFORE_RE.search(line[: match.start()])
        if head_name:
            text = f"{head_name.group(1)}{text}"
        text = text.replace(" 》", "》").replace("（ ", "（").rstrip("；;。，,")
        if text and text not in items:
            items.append(text)
        if len(items) >= MAX_BASIS_ITEMS:
            break
    return items


def detection_basis(report_data: Any, report_text: str = "") -> str:
    """报告检测依据：正文「检测依据」章节优先，缺失时回落结构化 detectionStandards"""
    items: List[str] = basis_from_text(report_text)
    if not items and isinstance(report_data, dict):
        raw: Any = report_data.get("detectionStandards")
        if isinstance(raw, list):
            items = _structured_basis(raw)
        elif isinstance(raw, str) and raw.strip():
            items = [raw.strip()]
    return _join_unique(items)


def _structured_basis(raw: Any) -> List[str]:
    """把结构化判定依据（judgStandards）整理为「名称(编号)」条目"""
    items: List[str] = []
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    if not isinstance(raw, list):
        return items
    for entry in raw:
        if isinstance(entry, dict):
            code: str = ""
            for key in CODE_KEYS:
                value = entry.get(key)
                if isinstance(value, str) and value.strip():
                    code = value.strip()
                    break
            name: str = ""
            for key in NAME_KEYS:
                value = entry.get(key)
                if isinstance(value, str) and value.strip():
                    name = value.strip()
                    break
            if name and code:
                items.append(f"{name}({display_code(code)})")
            elif code or name:
                items.append(display_code(code) if code else name)
        elif isinstance(entry, str) and entry.strip():
            items.append(entry.strip())
    return items


def _segment_value(segment: str) -> str:
    """取标签段里「值」部分：截断后续字段标签、去掉分隔符与空白"""
    value: str = str(segment or "")
    cut = JUDG_CUT_RE.search(value)
    if cut:
        value = value[: cut.start()]
    return value.strip(" ：:;；,，、|")


def _judg_segments(text: str, label: str) -> List[str]:
    """取「标签：值」段，支持被 PDF 折行的多标准续接

    仅当上一行以分隔符（、，；/ 及 和）结尾时才续接下一行，避免把无关内容并进判定依据。
    注意：栏位值本身就是占位符（如「/」）时不续接，否则占位符会被下一行内容错误补齐。
    """
    segments: List[str] = []
    lines: List[str] = str(text or "").splitlines()
    pattern = re.compile(label + r"\s*[:：]?\s*(.*)$")
    for index, raw in enumerate(lines):
        matched = pattern.search(raw)
        if not matched:
            continue
        segment: str = (matched.group(1) or "")[:200]
        pointer: int = index
        while (
            segment.rstrip().endswith(WRAP_TAIL_CHARS)
            and _segment_value(segment) not in JUDG_PLACEHOLDERS
            and pointer + 1 < len(lines)
            and pointer - index + 1 < MAX_WRAP_LINES
            and len(segment) < 160
        ):
            nxt: str = lines[pointer + 1].strip()
            if not nxt or JUDG_CUT_RE.match(nxt):
                break
            pointer += 1
            segment = f"{segment}{nxt}"
        segments.append(segment)
    return segments


def judg_basis_from_text(text: str) -> List[str]:
    """从正文「判定依据/评定依据/验收依据…」标签处抽取，编号优先，其次标签行的原始描述"""
    if not text:
        return []
    items: List[str] = []
    for label in JUDG_LABELS:
        for segment in _judg_segments(text, label):
            segment = _segment_value(segment)
            codes: List[str] = extract_std_codes(segment)
            if codes:
                for code in codes:
                    shown: str = display_code(code)
                    if shown not in items:
                        items.append(shown)
            elif 1 < len(segment) <= 80 and segment not in items:
                items.append(segment)
            if len(items) >= MAX_BASIS_ITEMS:
                break
    return items


def judg_basis(data: Any, text: str = "") -> str:
    """判定依据：结构化 judgStandards 优先，正文标签行正则兜底"""
    items: List[str] = []
    if isinstance(data, dict):
        items = _structured_basis(data.get("judgStandards"))
    if not items:
        items = judg_basis_from_text(text)
    return _join_unique(items)


def judg_basis_state(data: Any, text: str = "") -> Tuple[List[str], str]:
    """判定依据抽取 + 栏位状态，用于「没有该栏 → 不比对 / 有栏但为空 → 判不一致」的口径。

    返回 (条目列表, 状态)：
    - JUDG_STATE_VALUE：栏位存在且有值（结构化优先，其次正文标签行）；
    - JUDG_STATE_EMPTY：正文里有「判定依据」栏位，但值为空白（业务口径：视为「有」，判不一致）；
    - JUDG_STATE_ABSENT：全文没有该栏位，或栏位值为「/」「\\」等占位符（业务口径：视为「没有」，不比对）。
    """
    items: List[str] = []
    if isinstance(data, dict):
        items = _structured_basis(data.get("judgStandards"))
    # 结构化值本身可能就是占位符（如「/」），业务口径视为「没有」
    items = [item for item in items if item.strip() and item.strip() not in JUDG_PLACEHOLDERS]
    if items:
        return items, JUDG_STATE_VALUE

    source: str = str(text or "")
    if not source:
        # 无结构化数据也无正文，无法判断栏位是否存在，按「没有」处理（不比对，避免误报）
        return [], JUDG_STATE_ABSENT

    seen_empty: bool = False
    for label in JUDG_LABELS:
        for raw in _judg_segments(source, label):
            value: str = _segment_value(raw)
            if not value:
                seen_empty = True
                continue
            if value in JUDG_PLACEHOLDERS:
                continue
            codes: List[str] = extract_std_codes(value)
            if codes:
                for code in codes:
                    shown: str = display_code(code)
                    if shown not in items:
                        items.append(shown)
            elif len(value) <= 80 and value not in items:
                items.append(value)
            if len(items) >= MAX_BASIS_ITEMS:
                break
    if items:
        return items, JUDG_STATE_VALUE
    if seen_empty:
        return [], JUDG_STATE_EMPTY
    return [], JUDG_STATE_ABSENT


def basis_equal(org_basis: str, rpt_basis: str) -> Tuple[bool, str]:
    """判定依据一致性比对。

    返回 (是否一致, 说明)：
    - 两侧标准编号集合相同 → 一致；
    - 编号集合相同但年代号不同 → 不一致（版本不同）；
    - 无编号可比时按归一化文本比对。
    """
    org_text: str = normalize_basis_text(org_basis)
    rpt_text: str = normalize_basis_text(rpt_basis)
    if org_text and org_text == rpt_text:
        return True, "原始记录与报告判定依据一致"

    org_codes: List[str] = extract_std_codes(org_basis)
    rpt_codes: List[str] = extract_std_codes(rpt_basis)
    org_set = {code for code in org_codes}
    rpt_set = {code for code in rpt_codes}
    if org_set and rpt_set:
        if org_set == rpt_set:
            return True, "原始记录与报告判定依据一致"
        org_base = {code.split("-")[0] for code in org_set}
        rpt_base = {code.split("-")[0] for code in rpt_set}
        if org_base == rpt_base:
            return False, "原始记录与报告判定依据标准版本不同（年代号不一致）"
        # 一侧编号集合是另一侧的真子集：属于「多/少一条标准」，必须判不一致并写明缺哪条，
        # 不能被文本相似度或集合覆盖关系「收敛成一致」（否则缺失标准会被漏审）。
        if rpt_set < org_set:
            missing: List[str] = [display_code(code) for code in sorted(org_set - rpt_set)]
            return False, f"原始记录比报告多出判定依据标准（{'、'.join(missing)}），报告未引用"
        if org_set < rpt_set:
            extra: List[str] = [display_code(code) for code in sorted(rpt_set - org_set)]
            return False, f"报告比原始记录多出判定依据标准（{'、'.join(extra)}），原始记录未引用"
        return False, "原始记录与报告判定依据不一致"

    if org_text and rpt_text:
        return False, "原始记录与报告判定依据不一致"
    return False, "判定依据无法比对"


NO_ORIGIN_TEXT: str = "无原始记录文件"


def judg_branch(payload: Dict[str, Any]) -> str:
    """判定依据审核分支：origin（有原始记录）/ no_origin（无原始记录）/ 空"""
    if not isinstance(payload, dict) or not payload:
        return ""
    org_judg: str = str(payload.get("orgJudg", "") or "").strip()
    return "no_origin" if org_judg == NO_ORIGIN_TEXT else "origin"

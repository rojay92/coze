"""检测依据 / 判定依据 的提取与一致性比对工具。

供「标准规范审核（报告）」节点与「审核结果网页展示」节点共用，保证两侧口径一致：
- 检测依据：报告正文「检测依据」章节原文 + 结构化 detectionStandards 兜底（仅陈列）；
- 判定依据：结构化 judgStandards 优先，正文「判定依据/评定依据/验收依据…」标签行正则兜底；
- 一致性：标准编号集合比对为主，文本归一化比对为辅。
"""
import re
from typing import Any, Dict, List, Tuple

# 标准编号（含年代号），如 GB 50204-2015 / JGJ/T 23-2011
STD_CODE_RE = re.compile(
    r"((?:GB|GBZ|JGJ|JTG|JTS|CECS|JC|CJ|SL|TB|YB|HG|SN|DB|DBJ|HJ|AQ|ISO)"
    r"(?:/[A-Z]+)?\s*\d+(?:\.\d+)*\s*[-—–－]\s*\d{4})",
    re.IGNORECASE,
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


def judg_basis_from_text(text: str) -> List[str]:
    """从正文「判定依据/评定依据/验收依据…」标签处抽取，编号优先，其次标签行的原始描述"""
    if not text:
        return []
    items: List[str] = []
    for label in JUDG_LABELS:
        pattern = re.compile(label + r"\s*[:：]?\s*([^\n]{0,160})")
        for match in pattern.finditer(text):
            segment: str = match.group(1)
            cut = JUDG_CUT_RE.search(segment)
            if cut:
                segment = segment[: cut.start()]
            segment = segment.strip(" ：:;；,，、|")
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

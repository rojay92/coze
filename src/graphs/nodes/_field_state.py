"""字段存在性三态判定公共工具（统一口径）

字段取值按以下四态判定：

- ``absent``      ：文档中不存在该字段的标签/表头 → **不判定**（视为通过，不输出审核条目）
- ``blank``       ：存在该字段标签但取值为空串/纯空白 → **判不通过**（字段存在但空白未填写）
- ``placeholder`` ：取值为占位符（``/`` ``\\`` ``／`` ``＼`` ``—`` ``-`` ``无`` ``不适用`` 等）→ **不判定**（视为通过）
- ``value``       ：有实际取值 → 按业务规则判定

约定与注意事项：
1. **空串绝不是占位符**，必须判为 ``blank``，否则「字段存在但空白」会被放行；
2. 模型未声明状态（``declared`` 缺失/非法）且取值为空时，按 ``absent`` 处理 ——
   「不可判定」不判不通过，避免抽取侧漏输出状态导致大面积误报；
3. 模型声明与取值自相矛盾时以取值为准（非空取值不可能是不存在/占位符）。
"""
import re
from typing import Any, Dict, List, Tuple

STATE_ABSENT = "absent"
STATE_BLANK = "blank"
STATE_PLACEHOLDER = "placeholder"
STATE_VALUE = "value"

ALL_STATES = (STATE_ABSENT, STATE_BLANK, STATE_PLACEHOLDER, STATE_VALUE)

# 占位符取值集合（**空串不得进入本集合**）
# 除常见符号占位符外，半角连字符/减号（``-``）与 ``N/A`` 在检测报告表格里同样表示「不适用」，
# 若漏掉会把「地质锤 - -」这类行误判成字段缺失（线上实例）。
PLACEHOLDER_TOKENS = frozenset(
    {
        "/", "\\", "／", "＼", "—", "–", "－", "-", "--", "---",
        "无", "不适用", "不涉及", "无此项", "n/a", "na",
    }
)

# 占位符字符（不含空串）：用于识别「//」「／／」「--」这类粘连写法
_NA_CHAR_RUN_RE = re.compile(r"^[/\\／＼\-–－—]{1,4}$")

# 模型可能输出的状态别名 → 标准状态
_STATE_ALIASES: Dict[str, str] = {
    "absent": STATE_ABSENT,
    "missing": STATE_ABSENT,
    "not_found": STATE_ABSENT,
    "不存在": STATE_ABSENT,
    "无该字段": STATE_ABSENT,
    "未出现": STATE_ABSENT,
    "无标签": STATE_ABSENT,
    "blank": STATE_BLANK,
    "empty": STATE_BLANK,
    "空白": STATE_BLANK,
    "空": STATE_BLANK,
    "未填写": STATE_BLANK,
    "存在但为空": STATE_BLANK,
    "placeholder": STATE_PLACEHOLDER,
    "na": STATE_PLACEHOLDER,
    "占位符": STATE_PLACEHOLDER,
    "不适用": STATE_PLACEHOLDER,
    "value": STATE_VALUE,
    "有值": STATE_VALUE,
    "已填写": STATE_VALUE,
}


def normalize_field_state(value: Any) -> str:
    """把模型声明/历史写法归一为标准四态；无法识别返回空串"""
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return ""
    if text in _STATE_ALIASES:
        return _STATE_ALIASES[text]
    if text in ALL_STATES:
        return text
    return ""


def is_placeholder_value(value: Any) -> bool:
    """取值是否为「不适用」占位符（空串不算占位符）"""
    text = str(value if value is not None else "").strip()
    if not text:
        return False
    if text in PLACEHOLDER_TOKENS:
        return True
    lowered = text.lower()
    if lowered in PLACEHOLDER_TOKENS:
        return True
    # 多个占位符字符粘连（文本层丢空格时会出现 "//"、"／／"、"--"）
    return bool(_NA_CHAR_RUN_RE.match(text))


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def field_state(value: Any, declared: Any = "") -> str:
    """判定单个字段的存在性状态（四态之一）

    :param value: 抽取到的取值（外部输入，允许 None/非字符串）
    :param declared: 抽取侧声明的状态（可选，优先采信，但与取值矛盾时以取值为准）
    """
    text = _text(value)
    state = normalize_field_state(declared)
    if text:
        # 非空取值：只可能是占位符或真实取值
        return STATE_PLACEHOLDER if is_placeholder_value(text) else STATE_VALUE
    # 取值为空：采信声明；未声明按 absent（不可判定不判不通过）
    if state in (STATE_ABSENT, STATE_BLANK, STATE_PLACEHOLDER):
        return state
    return STATE_ABSENT


def state_map(raw: Any) -> Dict[str, str]:
    """读取抽取结果中的 fieldState 映射（非 dict 时返回空表）"""
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        state = normalize_field_state(value)
        if state:
            result[key] = state
    return result


def read_state(states: Any, key: str) -> str:
    """从 fieldState 映射中读取指定字段的状态（缺失返回空串）"""
    if not isinstance(states, dict):
        return ""
    return normalize_field_state(states.get(key))


def is_judged_state(state: str) -> bool:
    """该状态是否需要产出判定结论（只有 blank / value 需要）"""
    return state in (STATE_BLANK, STATE_VALUE)


# ---------------------------------------------------------------------------
# 文本层「表行取值」定位：把「对象名+列名」形式的字段名映射回原文行，
# 判断该行取值是否只是不适用占位符（/ - 无 等）。
# 用于「字段缺失」假阳性抑制：仪器设备表里「地质锤 / /」这类行表示该栏不适用，
# 不是漏填；但文本层形态多变，必须同时兼容一行多格、一格一行、无空格粘连三形态。
# ---------------------------------------------------------------------------

# 表格行单元格分隔符（文本层单元格多以空白/竖线分隔，全角空格也算）
_CELL_SPLIT_RE = re.compile(r"[\s\u3000|｜丨]+")
# 单元格里需要剔除的首尾标点
_CELL_TRIM_CHARS = " \u3000，。；、,.;:：()（）[]【】“”'\""
# 序号/数量列的允许位数（≤3 位数字视为计数列，不影响占位符判定）
_MAX_COUNT_DIGITS = 3
# 「对象名+列名」复合字段名的列名后缀（按长到短匹配）
_ROW_COLUMN_SUFFIXES: Tuple[str, ...] = (
    "唯一性编号", "出厂编号", "设备编号", "仪器编号", "检定证书编号", "证书编号",
    "型号规格", "规格型号", "型号", "编号", "数量", "台数", "精度", "规格",
    "名称", "产地", "备注",
)
# 表题片段（"表5-1"、"一览表" 等）不是对象名，不作为行定位键
_TABLE_TITLE_RE = re.compile(r"^表\s*\d")
_TABLE_TITLE_TAILS: Tuple[str, ...] = ("表", "清单", "目录", "汇总")
# 表头特征词：用于确认「整块占位」前面确实是一张表（人员/设备/参数类表格通用列名）
_TABLE_HEADER_HINTS: Tuple[str, ...] = (
    "姓名", "性别", "岗位", "职务", "职称", "证书", "编号", "签字", "签名",
    "专业", "学历", "年龄", "职责", "数量", "型号", "规格", "名称", "单位", "日期",
)


def is_count_cell(token: Any) -> bool:
    """单元格是否为序号/数量类的短数字（不影响「占位符」判定）"""
    text = str(token or "").strip()
    return text.isdigit() and 0 < len(text) <= _MAX_COUNT_DIGITS


def _is_cell_token(token: Any) -> bool:
    """单元格是否属于「非取值类」片段：占位符或短数字"""
    return is_placeholder_value(token) or is_count_cell(token)


def _normalize_cells(text: Any) -> str:
    """在占位符字符两侧补空格，保证「1/2」「//」这类粘连写法能被切分"""
    raw = str(text if text is not None else "")
    return re.sub(r"[/\\／＼]", lambda match: f" {match.group(0)} ", raw)


def _cell_tokens(text: Any) -> List[str]:
    """把一行文本切成单元格片段（已去首尾标点，空片段丢弃）"""
    tokens: List[str] = []
    for chunk in _CELL_SPLIT_RE.split(_normalize_cells(text)):
        cleaned = chunk.strip(_CELL_TRIM_CHARS)
        if cleaned:
            tokens.append(cleaned)
    return tokens


def _na_count(tokens: List[str]) -> int:
    """统计片段中占位符单元格的个数"""
    return sum(1 for token in tokens if is_placeholder_value(token))


def _is_table_title_segment(segment: str) -> bool:
    """是否是表题类片段（"表5-1"、"一览表"），此类片段不能当对象名定位行"""
    if _TABLE_TITLE_RE.match(segment):
        return True
    return segment.endswith(_TABLE_TITLE_TAILS)


def label_row_keys(label: Any) -> List[str]:
    """把字段名拆成可在原文行内定位的「对象名」候选键

    例：``表5-1 仪器设备投入一览表的地质锤型号``
    → ``["表5-1 ...的地质锤型号", "表5-1 ...的地质锤", "地质锤"]``（表题片段会被剔除）。
    """
    text = str(label or "").strip()
    if not text:
        return []
    parts: List[str] = [text]
    parts.extend(part.strip() for part in re.split(r"[、,，;；/|｜]+", text) if part.strip())
    keys: List[str] = []
    for part in parts:
        candidates: List[str] = [part]
        for suffix in _ROW_COLUMN_SUFFIXES:
            if not (part.endswith(suffix) and len(part) > len(suffix)):
                continue
            head = part[: -len(suffix)].strip(" 　的:：")
            candidates.append(head)
            # 复合字段名里常带表题前缀（"表5-1 仪器设备投入一览表的地质锤"），取最后一段对象名
            segments = [seg.strip(" 　的:：") for seg in re.split(r"[\s\u3000的]+", head)]
            candidates.extend(seg for seg in segments if seg)
            break
        for candidate in candidates:
            if len(candidate) < 2 or candidate in keys:
                continue
            if _is_table_title_segment(candidate):
                continue
            keys.append(candidate)
    return keys


def _na_row_snippet(lines: List[str], index: int, key: str) -> str:
    """判断 key 所在行（含紧邻的纯取值单元格行）是否只有占位符，返回命中片段"""
    rest = lines[index].replace(key, " ")
    tokens = _cell_tokens(rest)
    if tokens and not all(_is_cell_token(token) for token in tokens):
        # 同行还有真实取值（编号/型号/日期等）：只看紧邻对象名的连续取值单元格
        run: List[str] = []
        for token in tokens:
            if not _is_cell_token(token):
                break
            run.append(token)
        return " ".join(run) if _na_count(run) >= 2 else ""
    # 对象名独占一行（PDF 表格常见「一格一行」）：向下收集纯取值单元格，遇文本行立即停止
    collected: List[str] = list(tokens)
    cursor: int = index + 1
    while cursor < len(lines) and cursor <= index + 5 and _na_count(collected) < 2:
        cells = _cell_tokens(lines[cursor])
        if not cells or not all(_is_cell_token(cell) for cell in cells):
            break
        collected.extend(cells)
        cursor += 1
    return " ".join(collected) if _na_count(collected) >= 2 else ""


def is_na_row_line(line: Any) -> bool:
    """整行是否都是「占位符/序号」类单元格（表格里“该栏不适用”的行）"""
    tokens = _cell_tokens(line)
    if not tokens:
        return False
    if not all(_is_cell_token(token) for token in tokens):
        return False
    return _na_count(tokens) >= 1


def find_na_block(text: Any, hints: Any = (), max_rows: int = 10) -> Tuple[str, int]:
    """定位「整块取值均为占位符」的表格块，返回 ``(块首行, 行数)``；未命中返回 ``("", 0)``

    适用场景：职业资格表、人员配置表等整块栏位不适用时，多行单元格统一填 ``/``（或 ``—``/``无``），
    这属于“该栏不适用”，既不是字段缺失，也不是格式异常。

    命中条件（全部满足，避免误食真实漏填的表格）：
    1. 连续 ≥2 行、≤ ``max_rows`` 行全部由占位符/序号单元格构成；
    2. 块内不含任何真实取值（姓名、编号、长数字等）；
    3. 块上方 5 行内能确认这是表格：命中 ≥2 个表头特征词，或命中调用方给的 ``hints``。

    兼容「一行多格」（``/ / / /``）与「一格一行」（``/`` 各占一行）两种文本层形态。
    """
    content = str(text if text is not None else "")
    if not content.strip():
        return "", 0
    hint_tokens: List[str] = [str(hint) for hint in (hints or []) if str(hint or "").strip()]
    lines: List[str] = content.splitlines()
    blocks: List[Tuple[int, int]] = []
    cursor: int = 0
    while cursor < len(lines):
        if not is_na_row_line(lines[cursor]):
            cursor += 1
            continue
        start: int = cursor
        while cursor < len(lines) and is_na_row_line(lines[cursor]):
            cursor += 1
        blocks.append((start, cursor))
    for start, end in blocks:
        row_count: int = end - start
        if row_count < 2 or row_count > max_rows:
            continue
        head_lines: List[str] = [line for line in lines[max(0, start - 5):start] if line.strip()][-5:]
        header_hits: int = sum(
            1 for hint in _TABLE_HEADER_HINTS if any(hint in line for line in head_lines)
        )
        hint_hit: bool = any(
            any(token in line for line in head_lines) for token in hint_tokens
        )
        if header_hits < 2 and not hint_hit:
            continue
        return lines[start].strip(), row_count
    return "", 0


def find_na_row(text: Any, labels: Any) -> Tuple[str, str]:
    """在文本层定位「对象名」所在行，判断该行取值是否只是不适用占位符

    返回 ``(命中的对象名键, 命中行片段)``；未命中返回 ``("", "")``。

    命中条件（两道都必须满足，避免放行真实漏填）：
    1. 对象名所在行（或向下连续的纯取值单元格行）里至少出现 **2 个**占位符单元格；
    2. 这些单元格之间不出现任何真实取值（编号、型号、日期、长数字等）。

    兼容三种文本层形态：
    - 一行多格：``3 地质锤 / / 1``；
    - 一格一行：``3`` / ``地质锤`` / ``/`` / ``/`` / ``1``（PDF 表格抽文本最常见）；
    - 无空格粘连：``3 地质锤//1``（先按占位符字符补空格再切分）。
    """
    content = str(text if text is not None else "")
    if not content.strip():
        return "", ""
    lines: List[str] = content.splitlines()
    label_list: List[Any] = list(labels) if isinstance(labels, (list, tuple)) else [labels]
    tried: List[str] = []
    for label in label_list:
        for key in label_row_keys(label):
            if key in tried:
                continue
            tried.append(key)
            for index, raw_line in enumerate(lines):
                if key not in raw_line:
                    continue
                snippet = _na_row_snippet(lines, index, key)
                if snippet:
                    return key, snippet
    return "", ""


"""编号位数确定性校验：从编码规则原文解析「合法位数集合」，替代大模型逐字符估算

背景：编号长度若交给大模型"目测"计数会稳定出错（实测把 20 位判成 18 位），
且规则正文里的「共X位」只是**基准位数**，特殊情况说明还给出 +1/-1 的变体。
因此长度判定改为确定性代码实现，大模型只负责固定字符与段位的语义比对。

位数口径：编号**含分隔符**（如 "-"）的总字符数，与规则中"共X位"的表述一致。

解析信号（按编号类型分段，段落由【类型】标记切分）：
1. 基准：共X位
2. 声明变体：X位完整示例 / 特殊情况下会有X位 / 可能有X位 / 位数则是X位 / 则是X位
3. 示例：完整示例：值 / 例如值 / 如值 —— 取其字符长度

三者取并集即为合法位数集合；解析不出时返回空集合，长度不判定（交大模型），
避免因规则文本异常引入新的误报。
"""
import logging
import re
from typing import Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# 规则文本中的编号类型分段标记（由 coding_rule_fetch 节点写入）
SECTION_MARKER_TPL: str = "【{}】"

# 参与长度校验的编号类型（原始记录编号不参与审核）
LENGTH_CHECK_TYPES: Tuple[str, ...] = ("报告编号", "委托编号", "任务编号", "样品编号")

# 判定结果三态
VERDICT_PASS: str = "pass"
VERDICT_FAIL: str = "fail"
VERDICT_UNKNOWN: str = "unknown"

# 合法位数合理区间（过滤掉把位数当示例、把示例当位数的噪声）
_MIN_LENGTH: int = 4
_MAX_LENGTH: int = 40
# 示例编号最小长度（避免把 "WT" 之类短片段当示例）
_MIN_EXAMPLE_LENGTH: int = 6

_SECTION_RE = re.compile(r"【([^】]+)】")
# 领域代码行：| 第2-3位 | 2位 | 固定 | GL | 领域代码 |
_DOMAIN_ROW_RE = re.compile(
    r"第\s*2\s*[-—~至]\s*3\s*位[^\n]*?\|\s*([A-Za-z]{2})\s*\|"
)
_BASE_RE = re.compile(r"共\s*(\d+)\s*位")
# 补充基准口径："一般情况下17位""通常为21位""一般为X位"（水利分册用这种写法，无"共X位"）
_BASE_ALT_RE = re.compile(r"(?:一般情况下|通常情况下|通常为|一般为|基准为)\s*(\d+)\s*位")
_DECLARED_RES: Tuple[re.Pattern[str], ...] = (
    re.compile(r"(\d+)\s*位完整示例"),
    re.compile(r"会有\s*(\d+)\s*位"),
    re.compile(r"可能有\s*(\d+)\s*位"),
    re.compile(r"位数则是\s*(\d+)\s*位"),
    re.compile(r"则是\s*(\d+)\s*位"),
)
_EXAMPLE_RE = re.compile(
    r"(?:完整示例|示例|例如|如)\s*[:：]?\s*([A-Za-z0-9]+(?:[-—][A-Za-z0-9]+)*)"
)
# 补充信号：多示例以顿号分隔（如 "示例：A、B"）、以及"修改一次的报告编号是 xxxX"这类后置示例
_EXTRA_EXAMPLE_RES: Tuple[re.Pattern[str], ...] = (
    re.compile(r"、\s*([A-Za-z0-9]+(?:[-—][A-Za-z0-9]+)*)"),
    re.compile(r"(?:编号是|编号为)\s*[:：]?\s*([A-Za-z0-9]+(?:[-—][A-Za-z0-9]+)*)"),
)


def split_sections(rule_text: str) -> Dict[str, str]:
    """按【类型】标记切分规则原文，返回 {类型: 段落文本}；无标记时返回空字典"""
    text = rule_text or ""
    matches: List[re.Match[str]] = list(_SECTION_RE.finditer(text))
    if not matches:
        return {}
    sections: Dict[str, str] = {}
    for index, match in enumerate(matches):
        name: str = match.group(1).strip()
        start: int = match.end()
        end: int = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections[name] = text[start:end].strip()
    return sections


def parse_allowed_lengths(section: str) -> Set[int]:
    """从单个类型的规则段落解析合法位数集合

    返回空集合表示"规则未声明位数"，调用方不得据此判不通过。
    """
    text = section or ""
    if not text.strip():
        return set()

    values: Set[int] = set()

    for match in _BASE_RE.finditer(text):
        values.add(int(match.group(1)))

    for match in _BASE_ALT_RE.finditer(text):
        values.add(int(match.group(1)))

    for pattern in _DECLARED_RES:
        for match in pattern.finditer(text):
            values.add(int(match.group(1)))

    for match in _EXAMPLE_RE.finditer(text):
        token: str = match.group(1).strip("-—")
        if (
            _MIN_EXAMPLE_LENGTH <= len(token) <= _MAX_LENGTH
            and any(char.isdigit() for char in token)
        ):
            values.add(len(token))

    for pattern in _EXTRA_EXAMPLE_RES:
        for match in pattern.finditer(text):
            token = match.group(1).strip("-—")
            if (
                _MIN_EXAMPLE_LENGTH <= len(token) <= _MAX_LENGTH
                and any(char.isdigit() for char in token)
            ):
                values.add(len(token))

    allowed: Set[int] = {value for value in values if _MIN_LENGTH <= value <= _MAX_LENGTH}
    return allowed


def allowed_lengths_by_type(rule_text: str) -> Dict[str, Set[int]]:
    """解析规则原文，返回 {编号类型: 合法位数集合}；无【类型】标记时返回空字典"""
    sections = split_sections(rule_text)
    if not sections:
        return {}
    result: Dict[str, Set[int]] = {}
    for code_type, section in sections.items():
        allowed: Set[int] = parse_allowed_lengths(section)
        if allowed:
            result[code_type] = allowed
            logger.info(f"编码规则位数解析[{code_type}]: 合法位数 {sorted(allowed)}")
        else:
            logger.warning(f"编码规则位数解析[{code_type}]: 未解析出位数，该类不判长度")
    return result


def format_lengths(allowed: Set[int]) -> str:
    """合法位数集合的可读文本，如 19/20/21"""
    return "/".join(str(value) for value in sorted(allowed))


def rule_domains_by_type(rule_text: str) -> Dict[str, Set[str]]:
    """解析规则原文，返回 {编号类型: 该类型规则声明的领域代码集合}"""
    sections = split_sections(rule_text)
    if not sections:
        return {}
    result: Dict[str, Set[str]] = {}
    for code_type, section in sections.items():
        domains: Set[str] = extract_rule_domains(section)
        if domains:
            result[code_type] = domains
            logger.info(f"编码规则领域代码[{code_type}]: {'/'.join(sorted(domains))}")
    return result
    return "/".join(str(value) for value in sorted(allowed))


def extract_rule_domains(section: str) -> Set[str]:
    """从规则表格中提取「第2-3位 固定 领域代码」的取值集合（如 GL / SY / TY）"""
    domains: Set[str] = set()
    for match in _DOMAIN_ROW_RE.finditer(section or ""):
        code: str = (match.group(1) or "").strip().upper()
        if len(code) == 2 and code.isalpha():
            domains.add(code)
    return domains


def extract_value_domain(value: str) -> str:
    """提取编号自带的领域代码（第2-3位两个字母），非字母开头编号返回空串表示不适用"""
    val: str = (value or "").strip().upper()
    if len(val) >= 3 and val[1:3].isalpha():
        return val[1:3]
    return ""


def domain_mismatch(rule_domains: Set[str], value: str) -> str:
    """领域不一致时返回说明文本，一致或无法判定时返回空串

    编码规则按领域分册（例如委托编号：公路/水运 14 位，水利/铁路/机场/智能 18 位），
    检索可能命中邻域分册；此时不能拿邻域位数判本领域编号，否则会产生误判。
    """
    if not rule_domains:
        return ""
    value_domain: str = extract_value_domain(value)
    if not value_domain:
        return ""
    normalized: Set[str] = {code.upper() for code in rule_domains}
    if value_domain in normalized:
        return ""
    return (
        f"编号领域代码{value_domain}与规则领域代码"
        f"{'/'.join(sorted(normalized))}不一致，长度不做判定"
    )


def check_length(
    allowed: Set[int], value: str, rule_domains: Optional[Set[str]] = None
) -> Tuple[str, str]:
    """校验编号长度，返回 (pass|fail|unknown, 说明)

    - allowed 为空：unknown，不判定（交大模型）；
    - 规则领域代码与编号领域代码不一致：unknown，不判定（避免拿邻域分册位数误判）；
    - 长度命中：pass，说明写"长度符合编码规则（N位，合法位数 …）"；
    - 长度未命中：fail，说明写"长度应为 … 位，实际 N 位"（并列全部合法位数）。
    """
    val: str = (value or "").strip()
    if not val or not allowed:
        return VERDICT_UNKNOWN, ""
    actual: int = len(val)
    legal: str = format_lengths(allowed)
    mismatch: str = domain_mismatch(rule_domains or set(), val)
    if mismatch:
        # 跨领域分册：长度合规时可直接放行（只可能放行，不会误判不通过）；
        # 长度不在本分册集合内时不做否决，交大模型只看段位结构。
        if actual in allowed:
            return VERDICT_PASS, (
                f"长度符合编码规则（{actual}位，合法位数 {legal} 位；{mismatch}，仅核对长度）"
            )
        return VERDICT_UNKNOWN, f"{mismatch}（实际{actual}位）"
    if actual in allowed:
        return VERDICT_PASS, f"长度符合编码规则（{actual}位，合法位数 {legal} 位）"
    return VERDICT_FAIL, f"长度应为 {legal} 位，实际 {actual} 位"


def _is_table_header(line: str) -> bool:
    """判断是否为段位表表头行（首列为「段位」）"""
    stripped: str = (line or "").strip()
    if not stripped.startswith("|"):
        return False
    cells: List[str] = [cell.strip() for cell in stripped.strip("|").split("|")]
    return bool(cells) and cells[0].startswith("段位")


def _split_span_by_header(
    lines: List[str], start: int, end: int
) -> List[Tuple[int, int]]:
    """同一连续表格块内若再次出现表头行，说明是紧邻的另一张表（两表之间没有说明文字）"""
    header_positions: List[int] = [
        index for index in range(start + 1, end) if _is_table_header(lines[index])
    ]
    if not header_positions:
        return [(start, end)]
    result: List[Tuple[int, int]] = []
    current: int = start
    for position in header_positions:
        if position > current:
            result.append((current, position))
        current = position
    if end > current:
        result.append((current, end))
    return result


def _table_spans(lines: List[str]) -> List[Tuple[int, int]]:
    """定位连续的 Markdown 表格行区间，返回 [(起始行, 结束行)]（结束行不含）

    连续表格块内出现新的表头行时会再次切分，避免两套紧邻的段位表被当成一张表。
    """
    spans: List[Tuple[int, int]] = []
    index: int = 0
    total: int = len(lines)
    while index < total:
        if not lines[index].lstrip().startswith("|"):
            index += 1
            continue
        start: int = index
        while index < total and (
            lines[index].lstrip().startswith("|") or not lines[index].strip()
        ):
            index += 1
        end: int = index
        while end > start and not lines[end - 1].strip():
            end -= 1
        spans.extend(_split_span_by_header(lines, start, end))
    return spans


def split_rule_blocks(section: str) -> List[str]:
    """把同一编号类型的规则段落按「独立段位表」切成多块（情况1/情况2 等）

    背景：水利、铁路、机场、智能分册的报告编号规则把「不使用工地代码（17 位）」
    与「使用工地代码（21 位）」两套段位表写在同一段正文里，两表之间只有说明文字、
    没有类型标记。若把两表合并解析，段位基准长度会变成 17+21=38 位，导致情况 2 的
    固定分隔符段位错位套用到情况 1 的编号上（线上 BSL-GCS032-260105 误判的根因）。

    切分规则：
    - 只有一张段位表：整段作为唯一块返回（单表规则行为完全不变）；
    - 多张段位表：以「表前是否存在说明文字」判断是否为新的一套规则，
      表前有文字 → 新块（文字归属新块）；表前无文字 → 视为同一套规则的续表，合并；
    - 表格之后的尾部说明归入最后一块。
    """
    text: str = (section or "").strip()
    if not text:
        return []
    lines: List[str] = text.splitlines()
    spans: List[Tuple[int, int]] = _table_spans(lines)
    if len(spans) < 2:
        return [text]

    blocks: List[str] = []
    cursor: int = 0
    for start, end in spans:
        preface: List[str] = [line for line in lines[cursor:start] if line.strip()]
        table_text: str = "\n".join(lines[start:end]).strip()
        if not preface and blocks and not _is_table_header(lines[start]):
            # 两表之间没有说明文字且不是新表头：同一套规则的续表，合并，避免把一张表拆成两套
            blocks[-1] = f"{blocks[-1]}\n{table_text}"
        else:
            blocks.append("\n".join(preface + [table_text]).strip())
        cursor = end
    tail: List[str] = [line for line in lines[cursor:] if line.strip()]
    if tail:
        if blocks:
            blocks[-1] = f"{blocks[-1]}\n" + "\n".join(tail)
        else:
            blocks.append("\n".join(tail))
    return [block for block in blocks if block.strip()]


def rule_blocks_by_type(rule_text: str) -> Dict[str, List[str]]:
    """按【类型】分段，再把每类规则按「独立段位表」切成多块：{类型: [规则块, ...]}"""
    result: Dict[str, List[str]] = {}
    for code_type, section in split_sections(rule_text).items():
        blocks: List[str] = split_rule_blocks(section)
        if blocks:
            result[code_type] = blocks
    return result


def extract_rule_examples(section: str) -> Set[str]:
    """提取规则正文中出现的示例编号（大写），用于"编号与规则示例一致即合规"的判定

    段位表无法覆盖全部特殊形态（如「工地代码只有 3 位」导致中间段位整体前移），
    而规则正文给出的示例本身就是权威合规样本，命中示例即可直接放行。
    """
    examples: Set[str] = set()
    text: str = section or ""
    for pattern in (_EXAMPLE_RE, *_EXTRA_EXAMPLE_RES):
        for match in pattern.finditer(text):
            token: str = match.group(1).strip("-—").upper()
            if (
                _MIN_EXAMPLE_LENGTH <= len(token) <= _MAX_LENGTH
                and any(char.isdigit() for char in token)
            ):
                examples.add(token)
    return examples



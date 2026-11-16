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

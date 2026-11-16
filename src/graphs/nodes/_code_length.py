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
from typing import Dict, List, Set, Tuple

logger = logging.getLogger(__name__)

# 规则文本中的编号类型分段标记（由 coding_rule_fetch 节点写入）
SECTION_MARKER_TPL: str = "【{}】"

# 参与长度校验的编号类型（原始记录编号无规则文档，不参与）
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


def check_length(allowed: Set[int], value: str) -> Tuple[str, str]:
    """校验编号长度，返回 (pass|fail|unknown, 说明)

    - allowed 为空：unknown，不判定（交大模型）；
    - 长度命中：pass，说明写"长度符合编码规则（N位，合法位数 …）"；
    - 长度未命中：fail，说明写"长度应为 … 位，实际 N 位"（并列全部合法位数）。
    """
    val: str = (value or "").strip()
    if not val or not allowed:
        return VERDICT_UNKNOWN, ""
    actual: int = len(val)
    legal: str = format_lengths(allowed)
    if actual in allowed:
        return VERDICT_PASS, f"长度符合编码规则（{actual}位，合法位数 {legal} 位）"
    return VERDICT_FAIL, f"长度应为 {legal} 位，实际 {actual} 位"

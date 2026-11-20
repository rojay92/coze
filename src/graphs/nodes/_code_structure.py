"""编号段位结构（段位/长度/类型/固定值）确定性解析与校验。

规则文档中的段位表形如：
    | 段位 | 长度 | 类型 | 固定值 | 含义 |
    | 第1位 | 1位 | 固定 | R | 任务标识 |
    | 第2-3位 | 2位 | 固定 | GL | 领域代码 |
    | 第4-7位 | 4位 | 可变 | - | 场所码 |

本模块把段位表解析成结构化段位，并按「固定值/类型」逐段核对编号，
用于替代大模型目测比对，避免计数与对齐误差。
"""

import logging
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

from graphs.nodes._code_length import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_UNKNOWN,
    domain_mismatch,
    extract_rule_domains,
    extract_rule_examples,
    format_lengths,
    parse_allowed_lengths,
    split_rule_blocks,
    split_sections,
)

logger = logging.getLogger(__name__)

# 段位表基准长度与实际编号位数允许的最大偏差（覆盖流水扩位 +1、追加 X +1/+2）
MAX_ALIGN_DELTA: int = 3


# 段位文本，如「第1位」「第2-3位」
_SPAN_RE = re.compile(r"^第\s*(\d+)\s*(?:-\s*(\d+)\s*)?位")
# 长度文本，如「2位」
_LEN_RE = re.compile(r"(\d+)")

_NO_VALUE_TOKENS: Set[str] = {"", "-", "—", "/", "无", "不固定"}


@dataclass
class Segment:
    """规则表中的一行段位定义"""

    start: int          # 起始位（1 基）
    end: int            # 结束位（1 基）
    length: int         # 该段占位长度
    kind: str           # 固定 / 可变 / 数字
    fixed_values: List[str]  # 固定值候选（如 S/X 表示二选一）
    meaning: str        # 含义

    @property
    def label(self) -> str:
        """段位的可读标签，用于问题描述"""
        if self.start == self.end:
            return f"第{self.start}位"
        return f"第{self.start}-{self.end}位"

    @property
    def is_domain(self) -> bool:
        """是否为「领域代码」段位（跨分册时需跳过）"""
        return "领域代码" in self.meaning


def _parse_row(line: str) -> Optional[Segment]:
    """解析一行段位表；非段位行返回 None"""
    raw = line.strip()
    if not raw.startswith("|"):
        return None
    cells: List[str] = [c.strip() for c in raw.strip("|").split("|")]
    if len(cells) < 4:
        return None

    span_match = _SPAN_RE.match(cells[0])
    if span_match is None:
        return None

    start = int(span_match.group(1))
    end = int(span_match.group(2)) if span_match.group(2) else start
    len_match = _LEN_RE.search(cells[1])
    length = int(len_match.group(1)) if len_match else (end - start + 1)
    if length <= 0:
        length = end - start + 1

    kind: str = cells[2]
    fixed_raw: str = cells[3] if len(cells) > 3 else ""
    meaning: str = cells[4] if len(cells) > 4 else ""

    fixed_values: List[str] = []
    if fixed_raw and (kind == "固定" or fixed_raw not in _NO_VALUE_TOKENS):
        # 「固定」类型下 - 就是字面量（分隔符）；「可变/数字」类型下 - 表示无固定值
        fixed_values = [p.strip() for p in re.split(r"[/、]", fixed_raw) if p.strip()]

    return Segment(
        start=start,
        end=end,
        length=length,
        kind=kind,
        fixed_values=fixed_values,
        meaning=meaning,
    )


def parse_segments(section: str) -> List[Segment]:
    """解析某类编号规则正文中的段位表，返回按起始位排序的段位列表"""
    segments: List[Segment] = []
    for line in (section or "").splitlines():
        segment = _parse_row(line)
        if segment is not None:
            segments.append(segment)
    segments.sort(key=lambda s: s.start)
    return segments


def segments_by_type(rule_text: str) -> Dict[str, List[Segment]]:
    """按【类型】分段解析全部段位表"""
    result: Dict[str, List[Segment]] = {}
    for code_type, section in split_sections(rule_text).items():
        segments = parse_segments(section)
        if segments:
            result[code_type] = segments
    return result


def _slice(value: str, start: int, length: int) -> Optional[str]:
    """按 0 基下标切片，越界返回 None"""
    end = start + length
    if start < 0 or end > len(value):
        return None
    return value[start:end]


def _is_domain_segment(segment: Segment) -> bool:
    """是否为「领域代码」段位（不同领域分册取值不同，需单独宽松处理）"""
    return "领域" in segment.meaning and segment.start == 2


def _segment_check(
    segment: Segment, value: str, delta: int, ignore_domain: bool = False
) -> Optional[str]:
    """核对单个段位：通过返回 None，否则返回问题描述"""
    if _is_domain_segment(segment):
        # 编号第2-3位含数字时不采用领域代码体系；跨分册命中时也不比对领域代码
        domain_piece: Optional[str] = _slice(value, 1, 2)
        if ignore_domain or domain_piece is None or not domain_piece.isalpha():
            return None

    nominal_start = segment.start - 1
    candidates: List[int] = [nominal_start]
    if delta != 0:
        # 特殊情况（流水扩位等）会让后续段位整体平移，左右对齐都接受
        candidates.append(nominal_start + delta)

    slices: List[str] = []
    for start in candidates:
        piece = _slice(value, start, segment.length)
        if piece is not None:
            slices.append(piece)
    if not slices:
        return None

    if segment.kind == "固定" and segment.fixed_values:
        expected: Set[str] = set(segment.fixed_values)
        if any(piece in expected for piece in slices):
            return None
        actual: str = slices[0]
        return f"{segment.label}应为固定值「{'/'.join(segment.fixed_values)}」，实际为「{actual}」"

    if segment.kind == "数字":
        if any(piece.isdigit() for piece in slices):
            return None
        actual = slices[0]
        return f"{segment.label}应为数字，实际为「{actual}」"

    return None


def check_segments(
    segments: List[Segment],
    value: str,
    ignore_domain: bool = False,
    max_delta: Optional[int] = None,
) -> Tuple[str, str]:
    """按段位表核对编号，返回（判定, 说明）

    ``max_delta``：段位表基准长度与实际位数的最大允许偏差。超过该偏差说明
    「这套段位表并不适用于该编号形态」（例如多套规则被误当成一套），此时返回
    unknown 而不是硬判固定值不符，避免把"表选错了"变成"编号不合规"。
    """
    raw: str = (value or "").strip()
    if not segments or not raw:
        return VERDICT_UNKNOWN, ""

    nominal: int = sum(segment.length for segment in segments)
    delta: int = len(raw) - nominal
    if max_delta is not None and abs(delta) > max_delta:
        return VERDICT_UNKNOWN, (
            f"段位表基准{nominal}位与实际{len(raw)}位偏差过大，不做段位判定"
        )

    problems: List[str] = []
    verified: List[str] = []
    value_domain: str = ""
    head: str = raw.upper()
    if len(head) >= 3 and head[1:3].isalpha():
        value_domain = head[1:3]

    for segment in segments:
        if segment.is_domain and (ignore_domain or not value_domain):
            # 跨分册或编号未采用领域代码体系时，跳过领域代码段
            continue
        problem = _segment_check(segment, raw, delta, ignore_domain)
        if problem:
            problems.append(problem)
        elif segment.kind == "固定" and segment.fixed_values:
            verified.append(f"{segment.label}={segment.fixed_values[0]}")

    if problems:
        return VERDICT_FAIL, "；".join(problems)

    detail: str = "、".join(verified) if verified else "无固定值段位"
    return VERDICT_PASS, detail


@dataclass
class RuleCase:
    """同一编号类型下的一套规则（如「不使用工地代码」「使用工地代码」两套）"""

    text: str                  # 该套规则原文（说明 + 段位表）
    allowed_lengths: Set[int]  # 该套规则的合法位数集合
    rule_domains: Set[str]     # 该套规则声明的领域代码
    segments: List[Segment]    # 该套规则的段位表
    examples: Set[str]         # 该套规则出现的示例编号（大写）


def build_rule_cases(rule_text: str) -> Dict[str, List[RuleCase]]:
    """按【类型】+「独立段位表块」构建候选规则集合：{类型: [RuleCase, ...]}

    单表规则只会产生 1 个 case，行为与改造前一致；合订规则（情况1/情况2）
    会产生多个 case，由 :func:`check_rule_cases` 按编号形态选表。
    """
    result: Dict[str, List[RuleCase]] = {}
    for code_type, section in split_sections(rule_text).items():
        cases: List[RuleCase] = []
        for block in split_rule_blocks(section):
            cases.append(
                RuleCase(
                    text=block,
                    allowed_lengths=parse_allowed_lengths(block),
                    rule_domains=extract_rule_domains(block),
                    segments=parse_segments(block),
                    examples=extract_rule_examples(block),
                )
            )
        if cases:
            result[code_type] = cases
            logger.info(f"编码规则候选套数[{code_type}]: {len(cases)}")
    return result


def _length_only_summary(cases: List[RuleCase], value: str, mismatch: str = "") -> str:
    """只按长度给出通过说明（段位表缺失或不适配时使用）"""
    actual: int = len(value)
    sets: List[Set[int]] = [case.allowed_lengths for case in cases if case.allowed_lengths]
    if not sets:
        return f"段位结构符合编码规则（{actual}位，规则未声明合法位数）"
    legal: str = format_lengths(set().union(*sets))
    if mismatch:
        return (
            f"长度符合编码规则（{actual}位，合法位数 {legal} 位；"
            f"编号领域代码与规则不一致，领域代码段不比对）"
        )
    return f"长度符合编码规则（{actual}位，合法位数 {legal} 位）"


def _case_pass_summary(
    case: RuleCase, value: str, detail: str, mismatch: str
) -> str:
    """长度与段位均通过时的说明"""
    actual: int = len(value)
    legal: str = format_lengths(case.allowed_lengths)
    parts: List[str] = [f"{actual}位，合法位数 {legal} 位"]
    if mismatch:
        parts.append("编号领域代码与规则领域代码不同，领域代码段不比对")
    if detail:
        parts.append(detail)
    return "长度与段位固定值均符合编码规则（" + "；".join(parts) + "）"


def check_rule_cases(
    cases: List[RuleCase],
    value: str,
    max_delta: int = MAX_ALIGN_DELTA,
    check_structure: bool = True,
) -> Tuple[str, str]:
    """在同一编号类型的多套规则中选表并校验，返回（判定, 说明）

    判定顺序：
    1. 编号与某套规则的示例完全一致 → 通过（示例本身即权威合规样本）；
    2. 长度过滤：只有实际位数落在其合法位数集合内的规则参与段位比对；
       全部不命中 → 不通过（合法位数取并集，写全）；
    3. 任一候选表段位通过 → 通过（同一长度可能对应多套形态，通过即合规）；
    4. 只有一套规则命中长度且其段位明确不符 → 不通过（保留确定性纠错能力）;
    5. 多套规则命中长度且全部不符 → unknown（情况归属不明，交大模型复核，
       不把"表可能选错"硬判成"编号不合规"）；
    6. 段位表缺失或与实际位数偏差超过 ``max_delta`` → 只给长度结论，
       不硬判固定值。
    """
    val: str = (value or "").strip()
    if not val or not cases:
        return VERDICT_UNKNOWN, ""
    actual: int = len(val)
    upper: str = val.upper()

    for case in cases:
        if upper in case.examples:
            logger.info(f"编码规则审核: 编号 {val} 命中规则示例，直接判通过")
            return VERDICT_PASS, f"与编码规则示例一致（{actual}位，示例 {upper}）"

    len_hits: List[RuleCase] = [
        case for case in cases if actual in case.allowed_lengths
    ]
    with_length: List[RuleCase] = [case for case in cases if case.allowed_lengths]
    if not with_length:
        # 规则未声明位数：长度不参与判定，但段位表仍可用于结构核对
        len_hits = list(cases)
    elif not len_hits:
        union: Set[int] = set().union(*[case.allowed_lengths for case in with_length])
        return VERDICT_FAIL, f"长度应为 {format_lengths(union)} 位，实际 {actual} 位"

    if not check_structure:
        # 旧式流水号（第2-3位非字母）不遵循领域编码体系，只核长度
        if not with_length:
            return VERDICT_UNKNOWN, ""
        return VERDICT_PASS, _length_only_summary(len_hits, val)

    # 单套规则沿用改造前语义（段位偏差不做限制，保留确定性纠错能力）；
    # 多套规则并存时才启用偏差保护，避免"表选错了"被当成"编号不合规"
    delta_limit: Optional[int] = max_delta if len(cases) > 1 else None

    # evaluated: (偏差, 规则, 判定, 说明, 领域不一致说明, 是否已做段位比对)
    evaluated: List[Tuple[Optional[int], RuleCase, str, str, str, bool]] = []
    for case in len_hits:
        mismatch: str = domain_mismatch(case.rule_domains, val)
        if not case.segments:
            evaluated.append((None, case, VERDICT_UNKNOWN, "", mismatch, False))
            continue
        nominal: int = sum(segment.length for segment in case.segments)
        delta: int = abs(actual - nominal)
        if delta_limit is not None and delta > delta_limit:
            evaluated.append((delta, case, VERDICT_UNKNOWN, "", mismatch, False))
            continue
        verdict, detail = check_segments(
            case.segments, val, ignore_domain=bool(mismatch), max_delta=delta_limit
        )
        evaluated.append((delta, case, verdict, detail, mismatch, True))

    passes = [item for item in evaluated if item[2] == VERDICT_PASS]
    if passes:
        passes.sort(key=lambda item: item[0] if item[0] is not None else max_delta + 1)
        _, case, _, detail, mismatch, _ = passes[0]
        logger.info(
            f"编码规则审核: 编号 {val} 命中候选规则（偏差{passes[0][0]}位），段位通过"
        )
        return VERDICT_PASS, _case_pass_summary(case, val, detail, mismatch)

    fails = [item for item in evaluated if item[2] == VERDICT_FAIL]
    if fails and len(len_hits) == 1:
        logger.info(f"编码规则审核: 编号 {val} 唯一候选规则段位不符（{fails[0][3]}）")
        return VERDICT_FAIL, fails[0][3]

    compared = [item for item in evaluated if item[5]]
    if not compared:
        # 所有候选表的段位表都缺失或与实际形态偏差过大：只给长度结论
        return VERDICT_PASS, _length_only_summary(len_hits, val)

    if len(fails) == len(compared):
        # 多套规则都做了段位比对且全部不符：情况归属不明，交大模型复核
        logger.warning(
            f"编码规则审核: 编号 {val} 在多套候选规则下段位均不符，"
            f"不作不通过判定，转大模型复核"
        )
    return VERDICT_UNKNOWN, ""


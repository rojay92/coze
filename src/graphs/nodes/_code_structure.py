"""编号段位结构（段位/长度/类型/固定值）确定性解析与校验。

规则文档中的段位表形如：
    | 段位 | 长度 | 类型 | 固定值 | 含义 |
    | 第1位 | 1位 | 固定 | R | 任务标识 |
    | 第2-3位 | 2位 | 固定 | GL | 领域代码 |
    | 第4-7位 | 4位 | 可变 | - | 场所码 |

本模块把段位表解析成结构化段位，并按「固定值/类型」逐段核对编号，
用于替代大模型目测比对，避免计数与对齐误差。
"""

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

from graphs.nodes._code_length import VERDICT_FAIL, VERDICT_PASS, VERDICT_UNKNOWN, split_sections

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
    segments: List[Segment], value: str, ignore_domain: bool = False
) -> Tuple[str, str]:
    """按段位表核对编号，返回（判定, 说明）"""
    raw: str = (value or "").strip()
    if not segments or not raw:
        return VERDICT_UNKNOWN, ""

    nominal: int = sum(segment.length for segment in segments)
    delta: int = len(raw) - nominal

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

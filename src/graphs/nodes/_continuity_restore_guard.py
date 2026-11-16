"""内容不连续伪影守卫（P1 兜底）

背景：表格内折行、同表跨页拆分会让大模型把「一个被拆开的编号」判成「内容不连续」。
即使抽取层已做还原，模型仍可能偶发误报。本模块在审核条目落盘前做一次确定性复核：

- 仅处理类型为「内容不连续」的条目；
- 从条目说明中解析被引用的编号片段；
- 回原文定位：两段是否同行/相邻行（中间只允许空行、页噪声、页标记）；
- 后一段所在行必须是「纯片段行」，拼接后形态合法；
- 全部满足 → 判定为折行/跨页伪影，剔除该条（静默，仅写日志）；
- 任一不满足 → 保留原条目（宁可误报，不可误放真实断号）。
"""
import re
import logging
from typing import Any, Dict, List, Tuple

from graphs.nodes._continuity_restore import (
    PAGE_MARKER_RE,
    _is_continuation_candidate,
    _is_page_noise,
    _pure_fragment,
    _shape_valid,
)

logger = logging.getLogger(__name__)

TYPE_CONTINUITY: str = "内容不连续"
# 编号形态 token：至少 4 位，且必须含数字（排除纯文字片段）
CODE_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_/]{3,}")
# 两段之间允许的最大行距（中间只能有空行/页噪声/页标记）
MAX_GAP_LINES: int = 3
# 单条说明最多解析的候选片段数
MAX_TOKENS: int = 6


def _is_continuity_item(item: Dict[str, Any]) -> bool:
    """条目是否为「内容不连续」类型（类型字段由上游 _infer_type 兜底填充）"""
    type_name: str = str(item.get("type", "") or "").strip()
    if TYPE_CONTINUITY in type_name:
        return True
    summary: str = str(item.get("summary", "") or "")
    return "不连续" in type_name or ("不连续" in summary and "拆分" in summary)


def _extract_tokens(summary: str) -> List[str]:
    """从说明中解析编号形态片段（去重保序，仅保留含数字的片段）"""
    tokens: List[str] = []
    for match in CODE_TOKEN_RE.finditer(str(summary or "")):
        token: str = match.group(0)
        if token in tokens:
            continue
        if not any(char.isdigit() for char in token):
            continue
        tokens.append(token)
        if len(tokens) >= MAX_TOKENS:
            break
    return tokens


def _locate(lines: List[str], token: str) -> int:
    """定位片段首次出现的行号，找不到返回 -1"""
    for index, line in enumerate(lines):
        if token and token in line:
            return index
    return -1


def _gap_is_clean(lines: List[str], start: int, end: int) -> bool:
    """两段之间是否只包含空行/页噪声/页标记（保证相邻）"""
    for index in range(start + 1, end):
        probe: str = lines[index].strip()
        if not probe:
            continue
        if PAGE_MARKER_RE.match(probe):
            continue
        if _is_page_noise(probe):
            continue
        return False
    return True


def _judge(item: Dict[str, Any], lines: List[str]) -> Tuple[bool, str, List[str]]:
    """判断该条目是否为可还原的折行/跨页伪影，返回 (可还原, 还原值, 片段)"""
    summary: str = str(item.get("summary", "") or "")
    tokens: List[str] = _extract_tokens(summary)
    if len(tokens) < 2:
        return False, "", []
    for position in range(len(tokens) - 1):
        head: str = tokens[position]
        tail: str = tokens[position + 1]
        if not _is_continuation_candidate(tail):
            continue
        head_index: int = _locate(lines, head)
        tail_index: int = _locate(lines, tail)
        if head_index < 0 or tail_index < 0:
            continue
        if tail_index <= head_index or tail_index - head_index > MAX_GAP_LINES:
            continue
        if not _gap_is_clean(lines, head_index, tail_index):
            continue
        # 续行必须是「纯片段行」：整行只有该片段（允许首尾标点），排除正文段落
        if _pure_fragment(lines[tail_index].strip()) != tail:
            continue
        merged: str = head + tail
        if not _shape_valid(merged):
            continue
        return True, merged, [head, tail]
    return False, "", []


def drop_restorable_continuity_items(
    items: List[Dict[str, Any]],
    text: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """剔除「折行/跨页拆分」导致的内容不连续伪影条目

    :param items: 审核条目（内部结构：field/type/match/summary）
    :param text: 该份文件的原文（未还原或已还原均可，定位用）
    :return: (保留条目, 被剔除条目)
    """
    if not items or not isinstance(text, str) or not text.strip():
        return items, []
    lines: List[str] = text.split("\n")
    kept: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    for item in items:
        if not _is_continuity_item(item):
            kept.append(item)
            continue
        restorable, merged, fragments = _judge(item, lines)
        if restorable:
            dropped.append(
                {
                    "field": item.get("field", ""),
                    "fragments": fragments,
                    "restoredValue": merged,
                }
            )
            continue
        kept.append(item)
    if dropped:
        logger.info(
            "剔除折行/跨页伪影条目 %d 条（已还原为完整值，按内容连续处理）：%s",
            len(dropped),
            dropped,
        )
    return kept, dropped

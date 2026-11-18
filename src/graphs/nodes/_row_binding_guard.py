"""跨行错配守卫（确定性后置校验，不依赖大模型自觉）

背景：表格在文本层被压成字符流后，同一列上下两行的取值会紧邻出现，
例如「细度 45μm筛筛余量 ≥5.0 9.6 符合 3 安定性 沸煮法 ≤5.0 1.0 符合」。
大模型在同一窗口里看到两个「5.0」，容易把相邻两行的单元格当成同一字段的两次出现，
输出「字段不一致：细度技术要求同时列≥5.0和≤5.0，表述矛盾」这类跨行误报。

本模块的判定口径（只做减法，不新增问题）：
1. 取出条目文本里的「比较符 + 数值」token（如 ≥5.0 / ≤5.0）；
2. 若同一数值同时以「不小于」与「不大于」两种符号出现（数值相等、符号不同），
   说明两处取值本身并未不同，只是符号或行归属差异 → 不构成「字段不一致」，剔除该条；
3. 剔除时在原文里定位两处所在行并记录行标签（细度 / 安定性 …），用于日志取证。

注意：数值不同、编号/名称/日期类条目一律放行，不做任何过滤，
避免把真实的不一致（如两处报告编号不同、两处强度值不同）误杀。
"""
import logging
import re
from typing import Any, Dict, Iterable, List, Tuple

logger = logging.getLogger(__name__)

# 比较符 + 数值：≥5.0 / ≤5.0 / >5 / <5.0 / 全角符号
_CMP_TOKEN_RE = re.compile(r"([≥≤><＞＜]=?)\s*(\d+(?:\.\d+)?)")

_UPPER_SIGNS: Tuple[str, ...] = ("≥", ">")
_LOWER_SIGNS: Tuple[str, ...] = ("≤", "<")

# 行标签：去掉行首序号/标点后取开头的中文或字母词（如「细度」「安定性」）
_LABEL_PREFIX_RE = re.compile(r"^[\s\d.、,，)）(（|｜/／:：\-—_]+")
_LABEL_WORD_RE = re.compile(r"^([\u4e00-\u9fa5]{2,12}|[A-Za-z]{2,12})")

# 单个 token 最多回溯多少条出现位置（防止高频同形值拖慢）
_MAX_OCCURRENCE = 6
# 报告文本超过该长度时不做 token 定位（只按符号规则剔除，控制耗时）
_MAX_SCAN_CHARS = 400000


def _normalize_sign(sign: str) -> str:
    """全角比较符归一为半角"""
    return sign.replace("＞", ">").replace("＜", "<")


def _compare_tokens(text: str) -> List[Tuple[str, str, float]]:
    """提取 (符号, 原文 token, 数值) 三元组"""
    tokens: List[Tuple[str, str, float]] = []
    if not text:
        return tokens
    for matched in _CMP_TOKEN_RE.finditer(text):
        sign: str = _normalize_sign(matched.group(1))
        try:
            number: float = float(matched.group(2))
        except ValueError:
            continue
        tokens.append((sign, matched.group(0), number))
    return tokens


def _has_symbol_only_conflict(tokens: List[Tuple[str, str, float]]) -> bool:
    """同一数值同时出现「不小于」与「不大于」两种符号 → 取值本身相同，非取值不一致"""
    upper_values = {number for sign, _token, number in tokens if sign in _UPPER_SIGNS}
    lower_values = {number for sign, _token, number in tokens if sign in _LOWER_SIGNS}
    return bool(upper_values & lower_values)


def _line_label(line: str) -> str:
    """取一行的行标签（行首中文/字母词），取不到返回空串"""
    cleaned: str = _LABEL_PREFIX_RE.sub("", (line or "").strip())
    matched = _LABEL_WORD_RE.match(cleaned)
    if not matched:
        return ""
    return matched.group(1)


def _labels_of_token(text: str, token: str) -> List[str]:
    """定位 token 在原文中的出现位置，返回各出现行的行标签（去重保序）"""
    labels: List[str] = []
    if not token or not text:
        return labels
    start: int = 0
    while len(labels) < _MAX_OCCURRENCE:
        pos: int = text.find(token, start)
        if pos < 0:
            break
        line_start: int = text.rfind("\n", 0, pos) + 1
        line_end: int = text.find("\n", pos)
        if line_end < 0:
            line_end = len(text)
        label: str = _line_label(text[line_start:line_end])
        if label and label not in labels:
            labels.append(label)
        start = pos + len(token)
    return labels


def _rows_are_different(text: str, tokens: List[Tuple[str, str, float]]) -> bool:
    """两处取值是否落在不同行（行标签不同）—— 仅用于日志取证，不决定是否剔除"""
    if not text or len(text) > _MAX_SCAN_CHARS:
        return False
    token_texts: List[str] = []
    for _sign, token, _number in tokens:
        normalized: str = token.replace(" ", "")
        if normalized and normalized not in token_texts:
            token_texts.append(normalized)
    if len(token_texts) < 2:
        return False
    label_sets: List[List[str]] = [_labels_of_token(text, token) for token in token_texts[:2]]
    first: List[str] = label_sets[0]
    second: List[str] = label_sets[1]
    if not first or not second:
        return False
    return not set(first) & set(second)


def is_cross_row_symbol_conflict(item: Dict[str, Any], report_text: str) -> bool:
    """判断一条问题是否为「同一数值仅符号不同」的跨行/跨单元格误配"""
    if not isinstance(item, dict):
        return False
    field_text: str = str(item.get("field", "") or "").strip()
    summary_text: str = str(item.get("summary", "") or "").strip()
    merged: str = f"{field_text} {summary_text}".strip()
    if not merged:
        return False
    tokens: List[Tuple[str, str, float]] = _compare_tokens(merged)
    if len(tokens) < 2 or not _has_symbol_only_conflict(tokens):
        return False
    different_rows: bool = _rows_are_different(report_text, tokens)
    logger.info(
        "跨行错配守卫命中: field=%s, tokens=%s, 分属不同行=%s, summary=%s",
        field_text,
        [token for _sign, token, _num in tokens],
        different_rows,
        summary_text[:80],
    )
    return True


def drop_cross_row_binding_items(
    items: Iterable[Dict[str, Any]], report_text: str
) -> List[Dict[str, Any]]:
    """剔除「同一数值仅符号不同」类条目，返回保留下来的条目（保持原顺序）"""
    kept: List[Dict[str, Any]] = []
    dropped: int = 0
    for item in items:
        if is_cross_row_symbol_conflict(item, report_text):
            dropped += 1
            continue
        kept.append(item)
    if dropped:
        logger.info("跨行错配守卫：剔除 %d 条「同值异符号」误配条目", dropped)
    return kept

"""分片预筛工具（两阶段扫描的第一阶段）

第一阶段目标：用零成本的确定性规则先筛出一部分「明显可疑」的分片直接进入精审，
并为剩余分片提供低信息量判定（目录/点线/纯数字页无需精审），
只有既无规则信号、信息量又足够的分片才交给轻量模型做可疑度打分。

这样可以把「强模型精审」的分片量压到原来的 20%~40%，同时不降低覆盖面。
"""
import re
from typing import Any, Dict, List

# 目录点线行（如「1.2 检测项目 ......... 12」）
_TOC_DOT = re.compile(r"[.·‥…]{4,}\s*\d+\s*$", re.MULTILINE)
# 冒号结尾但没有取值（如「样品编号：」），需逐行匹配（MULTILINE）
_EMPTY_VALUE = re.compile(r"[:：][ \t]*$", re.MULTILINE)
# 占位符/待补充
_PLACEHOLDER = re.compile(r"(TO\s*DO|X{2,}|待\s*填|待\s*定|待\s*补|N\s*/?\s*A\b|此处填写)")
# 连续下划线/全角下划线留白
_UNDERLINE_BLANK = re.compile(r"[_＿]{4,}")
# 编号结构（第 N 部分/条/项/章/节）
_NUMBERED = re.compile(r"第\s*(\d{1,3})\s*(部分|条|项|章|节)")
# 判定一个分片是否「有可审内容」的最小字符数
MIN_MEANINGFUL_CHARS = 80
# 重复行判定阈值
MIN_DUPLICATE_LINES = 3
MIN_DUPLICATE_LINE_LEN = 12
# 编号重复/跳号触发阈值
MIN_NUMBER_ANOMALY = 2
# 有效信息占比阈值
MIN_INFO_DENSITY = 0.35


# 行首编号前缀（「第8部分第6条：」「第3条、」等），做重复指纹前先剔除，
# 否则所有带编号的条文都会被误判为同源
_LEADING_NUMBER_PREFIX = re.compile(
    r"^第\s*\d{1,3}\s*(?:部分|条|项|章|节)?\s*(?:第\s*\d{1,3}\s*(?:条|项))?\s*[:：、.．]?\s*"
)


def similar_line_groups(
    text: str,
    min_len: int = 25,
    head: int = 16,
    need: int = 6,
    min_ratio: float = 0.5,
) -> List[List[str]]:
    """模板化重复检测：剔除编号前缀后行首相同、长度足够的行成组出现，视为复制粘贴造成的重复

    报告里「第 N 部分第 M 条：××号构件回弹法检测……」这类条文，去掉编号后完全同源，
    用去数字后的行首做指纹即可低成本识别成片重复（比逐对计算相似度快得多）。
    同时要求该组占本片有效行的比例超过 min_ratio，避免把「同类条文的正常表述」
    误判为大面积复制粘贴。
    """
    groups: Dict[str, List[str]] = {}
    meaningful_lines: int = 0
    for line in (text or "").splitlines():
        stripped: str = line.strip()
        if len(stripped) < min_len:
            continue
        body: str = _LEADING_NUMBER_PREFIX.sub("", stripped)
        fingerprint: str = re.sub(r"[\s，。；：、（）()《》【】\-_/]+", "", body)
        fingerprint = re.sub(r"\d+", "", fingerprint)[:head]
        if len(fingerprint) < head // 2:
            continue
        meaningful_lines += 1
        groups.setdefault(fingerprint, []).append(stripped)
    if meaningful_lines <= 0:
        return []
    threshold: int = max(need, int(meaningful_lines * min_ratio))
    return [lines for lines in groups.values() if len(lines) >= threshold]


def _normalize_fingerprint(text: str) -> str:
    """指纹归一化：去掉空白与中英文标点，保留数字（数字是区分「模板」与「数据」的关键）"""
    return re.sub(r"[\s，。；：、（）()《》【】\[\]\-—~_/|｜·:：\"'“”‘’]+", "", text or "")


def _template_fingerprint(line: str, head: int = 16) -> str:
    """模板级指纹：剔除行首编号、去标点、删数字后取前 head 字（只代表「模板相同」）"""
    body: str = _LEADING_NUMBER_PREFIX.sub("", line.strip())
    fingerprint: str = re.sub(r"\d+", "", _normalize_fingerprint(body))[:head]
    return fingerprint if len(fingerprint) >= max(4, head // 2) else ""


def _data_fingerprint(line: str, head: int = 64) -> str:
    """数据级指纹：剔除行首编号、去标点、**保留数字**后取前 head 字（代表「数据相同」）"""
    body: str = _LEADING_NUMBER_PREFIX.sub("", line.strip())
    fingerprint: str = _normalize_fingerprint(body)[:head]
    return fingerprint if len(fingerprint) >= 8 else ""


_FIXED_LINE_RE = re.compile(
    r"(报告编号|报告名称|检测报告编号|第\s*\d{1,4}\s*[-—~至]\s*\d{1,4}\s*页|共\s*\d{1,4}\s*页|页码)"
)


def _is_fixed_line(line: str) -> bool:
    """页眉/页脚/表头/项目抬头行：每页固定出现，不参与「内容重复」判定"""
    return bool(_FIXED_LINE_RE.search(line or ""))


def data_duplicate_groups(
    text: str,
    min_len: int = 25,
    min_group: int = 2,
    head: int = 64,
    max_groups: int = 3,
) -> List[Dict[str, Any]]:
    """数据级重复检测：只有「数值也相同」才算真重复，并排除页眉页脚/表头行

    与 similar_line_groups 的区别（后者只代表「模板相同」）：
    1. 指纹**保留数字**，因此「同一模板、不同编号/数值」的记录行不会命中；
    2. 排除报告编号、页码区间、「共N页」等固定行；
    3. 只返回可自证分组的证据（组内原文 + 是否逐字一致）。
    """
    buckets: Dict[str, List[str]] = {}
    for line in (text or "").splitlines():
        stripped: str = line.strip()
        if len(stripped) < min_len or _is_fixed_line(stripped):
            continue
        fingerprint: str = _data_fingerprint(stripped, head)
        if not fingerprint:
            continue
        buckets.setdefault(fingerprint, []).append(stripped)

    groups: List[Dict[str, Any]] = []
    for key, lines in buckets.items():
        if len(lines) < min_group:
            continue
        normalized: List[str] = [_normalize_fingerprint(item) for item in lines]
        verbatim: bool = len(set(normalized)) == 1
        same_length: bool = len(set(len(item) for item in normalized)) == 1
        if not (verbatim or same_length):
            continue
        groups.append(
            {
                "key": key,
                "lines": lines,
                "count": len(lines),
                "verbatim": verbatim,
                "evidence": "verbatim" if verbatim else "data",
            }
        )
    groups.sort(key=lambda group: int(group.get("count", 0)), reverse=True)
    return groups[:max_groups]


def template_only_groups(text: str, min_len: int = 25, need: int = 6, min_ratio: float = 0.5) -> List[List[str]]:
    """模板级重复（仅作提示，不产出问题结论）：保留数字后仍不同的同模板记录行不在此列"""
    groups: List[List[str]] = []
    for lines in similar_line_groups(text, min_len=min_len, need=need, min_ratio=min_ratio):
        keys = {_data_fingerprint(line) for line in lines}
        if len(keys) <= 1:
            continue
        groups.append(lines)
    return groups


def rule_signals(text: str) -> List[str]:
    """返回该分片命中的「强信号」（命中即直接精审，不再走轻量模型预筛）

    强信号要求低误报：重复行、数据级重复、空值待填、下划线留白、占位符。
    「模板化重复」只作提示（hint_signals），不再单独触发精审；编号重复/跳号同理。
    """
    signals: List[str] = []
    if not text:
        return signals

    lines: List[str] = [line.strip() for line in text.splitlines()]
    meaningful: List[str] = [line for line in lines if len(line) >= MIN_DUPLICATE_LINE_LEN]

    # 1) 完全重复行：同一段落在分片内多次出现
    counter: Dict[str, int] = {}
    for line in meaningful:
        counter[line] = counter.get(line, 0) + 1
    duplicated: int = sum(1 for count in counter.values() if count >= MIN_DUPLICATE_LINES)
    if duplicated:
        signals.append(f"重复行{duplicated}处")

    # 2) 数据级重复（数值也相同的长行成组出现；仅模板相同的记录行不算）
    dup_groups: List[Dict[str, Any]] = data_duplicate_groups(text)
    if dup_groups:
        signals.append(f"数据重复{len(dup_groups)}组")

    # 3) 空值待填 / 占位符 / 下划线留白
    if _EMPTY_VALUE.search(text) or _UNDERLINE_BLANK.search(text):
        signals.append("存在空值待填")
    if _PLACEHOLDER.search(text):
        signals.append("存在占位符")

    return signals


def hint_signals(text: str) -> List[str]:
    """返回弱信号（编号重复/跳号/模板化重复等），仅作精审提示线索，不单独触发精审"""
    hints: List[str] = []
    if not text:
        return hints

    # 模板化重复（同模板、不同数据）：只作提示，不构成「内容重复」结论
    template_groups: List[List[str]] = template_only_groups(text)
    if template_groups:
        hints.append(f"模板化记录行{len(template_groups)}组（正常结构，仅提示）")

    numbers: List[int] = [int(match.group(1)) for match in _NUMBERED.finditer(text)]
    if not numbers:
        return hints
    seen: set = set()
    repeated: int = 0
    jumped: int = 0
    for index, value in enumerate(numbers):
        if value in seen:
            repeated += 1
        seen.add(value)
        if index > 0 and value - numbers[index - 1] > 1:
            jumped += 1
    if repeated >= MIN_NUMBER_ANOMALY:
        hints.append(f"编号重复{repeated}处")
    if jumped >= MIN_NUMBER_ANOMALY:
        hints.append(f"编号跳号{jumped}处")
    return hints


def info_density(text: str) -> float:
    """有效信息占比：字母/数字/汉字占非空白字符的比例"""
    chars: List[str] = [char for char in text if not char.isspace()]
    if not chars:
        return 0.0
    meaningful: int = 0
    for char in chars:
        if char.isalnum() or "\u4e00" <= char <= "\u9fff":
            meaningful += 1
    return meaningful / len(chars)


def is_low_value(text: str) -> bool:
    """判断分片是否为低信息量内容（目录、点线、纯符号页），这类分片无需精审"""
    stripped: str = (text or "").strip()
    if len(stripped) < MIN_MEANINGFUL_CHARS:
        return True
    lines: List[str] = [line.strip() for line in stripped.splitlines() if line.strip()]
    if not lines:
        return True
    toc_lines: int = sum(1 for line in lines if _TOC_DOT.search(line))
    if toc_lines >= max(3, len(lines) // 2):
        return True
    return info_density(stripped) < MIN_INFO_DENSITY


def prescreen_hints(signals: List[str], risk: int, reason: str) -> str:
    """把规则信号与轻量模型结论拼成给精审模型的可选提示（仅作参考，不改变判定口径）"""
    parts: List[str] = []
    if signals:
        parts.append("规则信号：" + "、".join(signals))
    if risk > 0 and reason:
        parts.append(f"预筛风险{risk}：{reason}")
    return "；".join(parts)

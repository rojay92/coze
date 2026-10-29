"""字段级锚点检索（Anchor Retrieval）

长文档里真正参与「字段级审核」的内容只占很小一部分（编号、日期、标准、仪器、结论、样品），
把整篇压成头尾截断既费 token 又漏信息。本模块按关键词/格式锚点定位到具体行，
只截取命中行及其上下文窗口，把 25~38 万字的报告压缩到几千字，供字段级节点使用。
"""
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 锚点输出总长上限（字符）
MAX_ANCHOR_CHARS = 9000
# 命中行前后保留的行数
WINDOW_BEFORE = 1
WINDOW_AFTER = 2
# 锚点文本少于该长度时视为失效，调用方应回退整篇截断
MIN_ANCHOR_CHARS = 200

# 锚点规则：(类别, 正则)
_ANCHOR_RULES: Tuple[Tuple[str, str], ...] = (
    ("number", r"(报告|委托|任务|样品|合同|项目|工程|检测)\s*编\s*号|编\s*号\s*[:：]|\bNo\.?\s*[:：]"),
    ("sample", r"(样品|试样|点位|测点)\s*(编号|名称|状态|来源|数量|规格)"),
    ("date", r"(收样|采样|检测|试验|签发|报告|成型|委托|送样|完成|出具)\s*日\s*期|日\s*期\s*[:：]|\d{4}\s*[年\-/]\s*\d{1,2}\s*[月\-/]\s*\d{1,2}"),
    ("standard", r"(GB|HJ|DB|JJG|ISO|CJ|SL|NY|SN|WS|CECS|T/)\s*/?\s*[A-Z]{0,3}\s*\d{2,}"),
    ("instrument", r"(仪器|设备|装置)\s*(名称|编号|型号|规格)|型\s*号\s*[:：]|(检定|校准)\s*(证书|日期|结果)"),
    ("conclusion", r"(检测|检验|评价|判定)\s*结\s*论|判\s*定\s*(依据|结果)|是否\s*合格|符\s*合\s*(要求|标准)"),
    ("person", r"(批准|审核|编制|签发|检测|主检)\s*(人|员|者)|授\s*权\s*签\s*字"),
)
_RULES_COMPILED: Tuple[Tuple[str, "re.Pattern[str]"], ...] = tuple(
    (name, re.compile(pattern)) for name, pattern in _ANCHOR_RULES
)


def build_anchor_text(
    text: str,
    kinds: Optional[Iterable[str]] = None,
    max_chars: int = MAX_ANCHOR_CHARS,
) -> str:
    """按锚点截取关键行窗口，返回带行号标记的片段文本；无命中返回空串"""
    if not text:
        return ""
    kinds_set: Optional[set] = set(kinds) if kinds is not None else None

    lines: List[str] = text.splitlines()
    hit_kinds: Dict[int, List[str]] = {}
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        for name, pattern in _RULES_COMPILED:
            if kinds_set is not None and name not in kinds_set:
                continue
            if pattern.search(line):
                hit_kinds.setdefault(index, []).append(name)

    if not hit_kinds:
        return ""

    # 命中行向上下扩展窗口，相邻窗口自然合并（用行号集合去重）
    selected: set = set()
    for index in hit_kinds:
        for offset in range(-WINDOW_BEFORE, WINDOW_AFTER + 1):
            position = index + offset
            if 0 <= position < len(lines):
                selected.add(position)

    blocks: List[str] = []
    total_chars: int = 0
    for position in sorted(selected):
        line: str = lines[position].strip()
        if not line:
            continue
        tags: List[str] = sorted(set(hit_kinds.get(position, [])))
        tag_text: str = "/".join(tags) if tags else "上下文"
        block: str = f"【{tag_text}】L{position + 1}: {line}"
        if total_chars + len(block) > max_chars:
            break
        blocks.append(block)
        total_chars += len(block) + 1

    return "\n".join(blocks)


def anchor_stats(text: str, anchor_text: str) -> Dict[str, Any]:
    """锚点压缩效果统计，用于日志与覆盖度透出"""
    total: int = len(text or "")
    kept: int = len(anchor_text or "")
    saved: int = max(0, total - kept)
    return {
        "mode": "anchor",
        "total_chars": total,
        "anchor_chars": kept,
        "saved_chars": saved,
        "save_ratio": round(saved / total, 4) if total else 0.0,
    }


def cover_excerpt(text: str, head_chars: int = 2500, max_chars: int = 4500) -> str:
    """封面片段：文档开头 + 编号/日期锚点窗口，供封面比对使用（不送整篇）"""
    if not text:
        return ""
    head: str = text[:head_chars]
    anchor: str = build_anchor_text(text, kinds=("number", "date", "sample"), max_chars=max_chars - len(head))
    if not anchor:
        return head
    return f"{head}\n\n===== 关键字段锚点窗口 =====\n{anchor}"


def field_level_excerpt(
    text: str,
    head_chars: int = 5000,
    tail_chars: int = 1500,
    anchor_chars: int = 12000,
) -> str:
    """字段级抽取用片段：文档开头（封面/目录/依据）+ 锚点窗口 + 结尾（结论/签署）

    解决整篇截断「只留头尾、丢掉中间字段」的问题，同时把输入压到万字符级。
    """
    if not text:
        return ""
    head: str = text[:head_chars]
    tail: str = text[-tail_chars:] if len(text) > tail_chars else ""
    anchor: str = build_anchor_text(text, max_chars=anchor_chars)
    parts: List[str] = [p for p in (head, anchor, tail) if p]
    return "\n\n===== 分段 =====\n".join(parts)

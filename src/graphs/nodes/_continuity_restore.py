"""断点内容还原：单元格折行（T1）与同表跨页续表（T2）的保守还原

设计口径（与审核方案一致）：
- 先还原、后判定：能唯一还原为完整值的，视为内容完整（静默，不产生审核条目）。
- 无法唯一还原（多候选 / 形态非法 / 结构锚定失败）一律放弃，不做任何猜测。
- 跨文件（T5）不还原；段落跨页（T3）与分栏（T4）不在本模块范围。

开关（默认开启，置 0 可单独回滚）：
- CONTINUITY_RESTORE_PDF=0   关闭 PDF 通道还原
- CONTINUITY_RESTORE_DOCX=0  关闭 DOCX 通道还原
"""
import os
import re
import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from graphs.nodes._extract_quality_helper import is_orphan_value_line, is_lone_label_line

logger = logging.getLogger(__name__)

# 单份文件允许的最大还原点数：超过即判定为「版面异常/抽取通道选错」，整体放弃还原
MAX_RESTORE_POINTS: int = 30


def _env_on(name: str) -> bool:
    """运行时读取开关（置 0/false/no 即关闭该通道，便于灰度与回滚）"""
    value: str = (os.getenv(name, "1") or "1").strip().lower()
    return value not in ("0", "false", "no", "off")
# 单次续行搜索允许跳过的最大行数（跳过的只能是空行/页噪声）
MAX_LOOKAHEAD_LINES: int = 2
# 允许还原的完整值长度区间
MIN_RESTORED_LEN: int = 6
MAX_RESTORED_LEN: int = 48


def _env_flag(name: str, default: str = "1") -> bool:
    """读取布尔开关：0/false/no 视为关闭"""
    return os.environ.get(name, default).strip().lower() not in ("0", "false", "no")


PDF_RESTORE_ENABLED: bool = _env_flag("CONTINUITY_RESTORE_PDF")
DOCX_RESTORE_ENABLED: bool = _env_flag("CONTINUITY_RESTORE_DOCX")

# 编号/数值形态片段：字母数字与连字符、下划线、斜杠、点（不含空格与中文）
FRAGMENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_/\.]*")
# 行尾片段（用于折行匹配）：取行末的片段，且其前是分隔符或行首
TAIL_FRAGMENT_RE = re.compile(r"(?:^|[\s|｜])([A-Za-z0-9][A-Za-z0-9\-_/\.]*)\s*$")
# 纯片段行：整行只有一个片段（允许首尾少量标点）
PURE_FRAGMENT_RE = re.compile(r"^[\s（(【\[]*([A-Za-z0-9][A-Za-z0-9\-_/\.]*)[\s）)】\]]*$")
# 行末「片段 空格 片段」形态（DOCX 单元格内多段被空格连接）
INLINE_TAIL_RE = re.compile(
    r"(?:^|[\s：:｜|])([A-Za-z0-9][A-Za-z0-9\-_/]{3,})\s([A-Za-z0-9][A-Za-z0-9\-_/]{1,})\s*$"
)
# 页标记
PAGE_MARKER_RE = re.compile(r"^【第(\d+)页】\s*$")
# 页噪声：页码页脚、续表/续页标记、纯数字行、水印类短行
PAGE_NOISE_RE = re.compile(
    r"^(?:第\s*\d+\s*页(?:\s*[，,、/]?\s*共\s*\d+\s*页)?"
    r"|共\s*\d+\s*页\s*第\s*\d+\s*页"
    r"|[-—]?\s*\d+\s*[-—]?"
    r"|续\s*表|（续）|\(续\)|接上页|接下页|续表\s*\d*)\s*$"
)


def _is_code_fragment(text: str) -> bool:
    """是否为一个编号/数值形态的片段（可含字母数字与 - _ / . ）"""
    if not isinstance(text, str):
        return False
    value: str = text.strip()
    if not value:
        return False
    return bool(FRAGMENT_RE.fullmatch(value))


# 常见计量单位后缀：数值+单位（如 58.3MPa）不是编号续行，必须排除，避免编号与数值被误拼
UNIT_SUFFIX_RE = re.compile(r"(?:MPa|kPa|GPa|kN|N|mm|cm|kg|mg|g|℃|°C|%|min|ms|h|s|d)$")
# 纯数值或数值+单位（如 58.3 / 60.6MPa / 62MPa）
NUMERIC_MEASURE_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:MPa|kPa|GPa|kN|N|mm|cm|kg|mg|g|℃|°C|%|min|ms|h|s|d)?$"
)


def _is_continuation_candidate(fragment: str) -> bool:
    """是否可作为编号续行片段：不含小数点/单位，且含字母或连字符

    保守取向：只处理高置信的编号形态；数值（含小数、带单位）一律不拼接，
    避免把「结果值」接到「样品编号」后面造成事实性错误。
    """
    value: str = (fragment or "").strip()
    if len(value) < 2:
        return False
    if not _is_code_fragment(value):
        return False
    if "." in value:
        return False
    if NUMERIC_MEASURE_RE.match(value):
        return False
    if UNIT_SUFFIX_RE.search(value):
        return False
    return _has_letter_or_hyphen(value)


def _has_letter_or_hyphen(text: str) -> bool:
    """是否含字母或连字符：用于排除纯数字多列的误拼（如 60.6 + 62）"""
    return bool(re.search(r"[A-Za-z\-]", text or ""))


def _shape_valid(value: str) -> bool:
    """还原结果的形态校验：长度合理、仅编号字符、含字母或连字符、不含小数与单位"""
    if not isinstance(value, str):
        return False
    merged: str = value.strip()
    if not (MIN_RESTORED_LEN <= len(merged) <= MAX_RESTORED_LEN):
        return False
    if not _is_code_fragment(merged):
        return False
    if "." in merged:
        return False
    if UNIT_SUFFIX_RE.search(merged):
        return False
    if not _has_letter_or_hyphen(merged):
        return False
    # 至少由两段字符组成（避免把单个孤立值当还原结果）
    return len(re.sub(r"[\-_/\.]", "", merged)) >= 4


def _is_page_noise(line: str) -> bool:
    """是否页眉页脚/页码/续表标记等非内容行"""
    text: str = (line or "").strip()
    if not text:
        return True
    if PAGE_NOISE_RE.match(text):
        return True
    return False


def _tail_fragment(line: str) -> str:
    """取行末的编号形态片段；取不到返回空串"""
    match = TAIL_FRAGMENT_RE.search(line or "")
    if not match:
        return ""
    return match.group(1)


def _pure_fragment(line: str) -> str:
    """整行只有单个片段时返回该片段，否则返回空串"""
    match = PURE_FRAGMENT_RE.match((line or "").strip())
    if not match:
        return ""
    return match.group(1)


def _next_content_index(lines: List[str], start: int, max_lookahead: int = MAX_LOOKAHEAD_LINES) -> int:
    """从 start 向后找第一个非空、非页噪声行；超过 max_lookahead 返回 -1"""
    limit: int = min(len(lines), start + max_lookahead + 1)
    for index in range(start, limit):
        probe: str = lines[index].strip()
        if not probe:
            continue
        if _is_page_noise(probe):
            continue
        # 页标记不是内容：跳过但保留原行（定位依赖它）
        if PAGE_MARKER_RE.match(probe):
            continue
        return index
    return -1


def _make_point(
    break_type: str,
    fragments: List[str],
    restored: str,
    page_range: str,
    field_hint: str,
    source: str,
    evidence: str,
) -> Dict[str, Any]:
    """构造一条还原位点（内部结构，不对外输出）"""
    return {
        "breakType": break_type,
        "fragments": list(fragments),
        "restoredValue": restored,
        "pageRange": page_range,
        "fieldHint": field_hint,
        "source": source,
        "evidenceLevel": evidence,
        "decision": "accepted",
    }


def _restore_inline_split(line: str, field_hint: str, source: str) -> Tuple[str, List[Dict[str, Any]]]:
    """修复同一行内被空格拆开的编号（DOCX 单元格内多段落常见形态）

    只匹配「行末两个编号片段」，且后一个是合法续行候选（不含小数/单位）、
    拼接后形态合法。纯数字多列（如 58.3 60.6）因不含字母且无连字符，天然被排除。
    """
    points: List[Dict[str, Any]] = []
    text: str = line or ""
    match = INLINE_TAIL_RE.search(text)
    if not match:
        return line, points
    head: str = match.group(1)
    tail: str = match.group(2)
    if not _is_continuation_candidate(tail):
        return line, points
    if not _has_letter_or_hyphen(head):
        return line, points
    # 收紧：被折行的编号前一段几乎总以数字结尾；排除「JGJ/T 23-2011」这类
    # 本身带空格的标准号写法，避免把规范编号误拼成一体
    if not head[-1].isdigit():
        return line, points
    merged: str = head + tail
    if not _shape_valid(merged):
        return line, points
    new_line: str = text[: match.start(1)] + merged + text[match.end(2) :]
    points.append(
        _make_point(
            break_type="T1",
            fragments=[head, tail],
            restored=merged,
            page_range="",
            field_hint=field_hint,
            source=source,
            evidence="medium",
        )
    )
    return new_line, points


def restore_wrapped_lines(
    lines: List[str],
    source: str,
    consumed: Set[int],
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """T1：把被换行拆开的编号片段按阅读顺序接回同一行

    约束（全部满足才还原）：
    - 上一行以编号形态片段结尾，且行长不超过 80（排除长段落）；
    - 向后最多 `MAX_LOOKAHEAD_LINES` 行内存在「纯片段行」（跳过空行与页噪声；
      页标记【第N页】不算内容，会跳过但保留）；
    - 下一行不含中文、冒号、表格分隔符（排除新标签/新表头/多列）；
    - 拼接结果形态合法，且与原文任一处完整值不冲突（若原文已有完整值，必须一致）。
    """
    points: List[Dict[str, Any]] = []
    rebuilt: List[str] = list(lines)
    # 并列值保护：一旦某几行被判为「多候选歧义」，后续不得再把它们的尾部当作新断点拼接
    protected: Set[int] = set()
    for index in range(len(lines)):
        if index in consumed or index in protected:
            continue
        current: str = lines[index]
        stripped: str = current.strip()
        if not stripped or len(stripped) > 80:
            continue
        if "：" in stripped or ":" in stripped:
            continue
        tail: str = _tail_fragment(stripped)
        if len(tail) < 4:
            continue
        # 收紧：折行编号的前一段以数字结尾；排除标准号前缀（JGJ/T、GB/T）
        if not tail[-1].isdigit():
            continue
        next_index: int = _next_content_index(lines, index + 1)
        if next_index < 0:
            continue
        next_line: str = lines[next_index].strip()
        if not next_line or "：" in next_line or ":" in next_line:
            continue
        if "|" in next_line or "｜" in next_line:
            continue
        next_frag: str = _pure_fragment(next_line)
        if not next_frag or len(next_frag) < 2:
            continue
        if not _is_continuation_candidate(next_frag):
            continue
        if re.search(r"[\u4e00-\u9fa5]", next_line):
            continue
        if _is_page_noise(next_line):
            continue
        merged: str = tail + next_frag
        if not _shape_valid(merged):
            continue
        # 歧义保护：若续行之后紧跟另一个同样可接的片段，说明存在多候选，放弃自动还原
        second_index: int = _next_content_index(lines, next_index + 1)
        if second_index >= 0:
            second_frag: str = _pure_fragment(lines[second_index].strip())
            if (
                second_frag
                and _is_continuation_candidate(second_frag)
                and _shape_valid(tail + second_frag)
            ):
                logger.info(
                    "断点还原：检测到下页/下行存在多个可接片段（%s / %s），按歧义放弃",
                    next_frag,
                    second_frag,
                )
                # 这几行是并列关系，后续不得再把它们的尾部当作新断点拼接
                protected.update({index, next_index, second_index})
                continue
        cut: int = stripped.rfind(tail)
        if cut < 0:
            continue
        merged_line: str = stripped[:cut] + merged
        points.append(
            _make_point(
                break_type="T1",
                fragments=[tail, next_frag],
                restored=merged,
                page_range="",
                field_hint="",
                source=source,
                evidence="medium",
            )
        )
        rebuilt[index] = merged_line
        # 续行已并入上一行：用空行占位（不删除，保持行索引稳定，避免影响页码/定位审核）
        rebuilt[next_index] = ""
        consumed.add(next_index)
    return rebuilt, points


def _page_blocks(lines: List[str]) -> List[Tuple[int, int, int]]:
    """按【第N页】标记切块，返回 [(page_no, start_idx, end_idx)]（start/end 均为行索引，不含标记行）"""
    markers: List[Tuple[int, int]] = []
    for index, line in enumerate(lines):
        match = PAGE_MARKER_RE.match(line.strip())
        if match:
            markers.append((index, int(match.group(1))))
    blocks: List[Tuple[int, int, int]] = []
    for position, (marker_index, page_no) in enumerate(markers):
        start: int = marker_index + 1
        end: int = markers[position + 1][0] if position + 1 < len(markers) else len(lines)
        blocks.append((page_no, start, end))
    return blocks


def _scan_back_candidates(lines: List[str], end: int, limit: int = 3) -> List[int]:
    """从页尾向前收集最多 limit 个非空、非噪声行索引（升序返回）"""
    found: List[int] = []
    for index in range(end - 1, -1, -1):
        probe: str = lines[index].strip()
        if not probe:
            continue
        if _is_page_noise(probe) or PAGE_MARKER_RE.match(probe):
            continue
        found.append(index)
        if len(found) >= limit:
            break
    return sorted(found)


def _scan_forward_candidates(lines: List[str], start: int, end: int, limit: int = 3) -> List[int]:
    """从页首向后收集最多 limit 个非空、非噪声行索引（升序返回）"""
    found: List[int] = []
    for index in range(start, end):
        probe: str = lines[index].strip()
        if not probe:
            continue
        if _is_page_noise(probe) or PAGE_MARKER_RE.match(probe):
            continue
        found.append(index)
        if len(found) >= limit:
            break
    return found


def restore_page_continuation(
    lines: List[str],
    consumed: Set[int],
    source: str,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """T2：同表跨页续表还原（仅编号/数值形态，保守处理）

    约束（全部满足才还原）：
    - 上页末尾 3 个内容行内存在以编号片段结尾的行；
    - 下页开头 3 个内容行内存在「纯片段行」，且候选中能构成合法拼接的**唯一**；
    - 下页候选行不含中文、冒号、表格分隔符（排除新表头/新章节）；
    - 拼接结果形态合法。
    页眉页脚与页码在扫描时跳过，但不从文本中删除（保留定位信息）。
    """
    points: List[Dict[str, Any]] = []
    rebuilt: List[str] = list(lines)
    blocks: List[Tuple[int, int, int]] = _page_blocks(lines)
    for position in range(len(blocks) - 1):
        prev_page_no, prev_start, prev_end = blocks[position]
        next_page_no, next_start, next_end = blocks[position + 1]
        prev_candidates: List[int] = [
            index for index in _scan_back_candidates(rebuilt, prev_end) if index >= prev_start
        ]
        next_candidates: List[int] = _scan_forward_candidates(rebuilt, next_start, next_end)
        # 唯一性：下页只有唯一一个片段能与上页尾部构成合法拼接
        matches: List[Tuple[int, int, str, str, str]] = []
        for last_index in reversed(prev_candidates):
            last_line: str = rebuilt[last_index].strip()
            if len(last_line) > 80 or "：" in last_line or ":" in last_line:
                continue
            tail: str = _tail_fragment(last_line)
            if len(tail) < 4:
                continue
            for next_index in next_candidates:
                if next_index in consumed:
                    continue
                next_line: str = rebuilt[next_index].strip()
                if re.search(r"[\u4e00-\u9fa5]", next_line):
                    continue
                next_frag: str = _pure_fragment(next_line)
                if not next_frag:
                    continue
                if not _is_continuation_candidate(next_frag):
                    continue
                merged: str = tail + next_frag
                if not _shape_valid(merged):
                    continue
                matches.append((last_index, next_index, tail, next_frag, merged))
            if matches:
                break
        if len(matches) != 1:
            # 无候选或多候选（歧义）→ 放弃，不做任何猜测
            continue
        last_index, next_index, tail, next_frag, merged = matches[0]
        last_line = rebuilt[last_index].strip()
        cut: int = last_line.rfind(tail)
        if cut < 0:
            continue
        rebuilt[last_index] = last_line[:cut] + merged
        consumed.add(next_index)
        # 下页续行已并入上页：用空行占位（不删除，保持行索引与页结构稳定）
        rebuilt[next_index] = ""
        points.append(
            _make_point(
                break_type="T2",
                fragments=[tail, next_frag],
                restored=merged,
                page_range=f"{prev_page_no}-{next_page_no}",
                field_hint="",
                source=source,
                evidence="medium",
            )
        )
    return rebuilt, points


SENTENCE_END_CHARS = "。！？!?；;：:…」』）)"
NEW_SECTION_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百\d]+[章节条款]|\d+[\.、．]|[一二三四五六七八九十]+[、\.]|表\s*\d|附图|附件|备注|注\s*[:：]|小计|合计|本页以下空白)"
)


def restore_paragraph_continuation(
    lines: List[str],
    consumed: Set[int],
    source: str,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """T3：段落跨页断裂还原（中文句子被页边界截断，保守处理）

    约束（全部满足才还原）：
    - 上页末尾 2 个内容行内，最后一行含中文、长度 ≥ 10、结尾不是句末标点、不含冒号（排除标签行）；
    - 下页开头 2 个内容行内，首个内容行以中文/字母数字开头、不是新章节/表头/标签行、不以冒号结尾；
    - 下页该行不是表格多列行（无 `|`），且唯一（无多个可接候选）；
    - 拼接后不产生超长行（≤ 200 字符）。
    仅拼接一处（上页末行 + 下页首行），不做多行合并，避免过度重排。
    """
    points: List[Dict[str, Any]] = []
    rebuilt: List[str] = list(lines)
    blocks: List[Tuple[int, int, int]] = _page_blocks(lines)
    for position in range(len(blocks) - 1):
        prev_page_no, prev_start, prev_end = blocks[position]
        next_page_no, next_start, next_end = blocks[position + 1]
        prev_index: int = _next_content_index(list(reversed(rebuilt[prev_start:prev_end])), 0)
        if prev_index < 0:
            continue
        last_index: int = prev_end - 1 - prev_index
        tail_line: str = rebuilt[last_index].strip()
        if (
            not tail_line
            or len(tail_line) < 10
            or len(tail_line) > 120
            or not re.search(r"[\u4e00-\u9fa5]", tail_line)
            or tail_line[-1] in SENTENCE_END_CHARS
            or "：" in tail_line
            or ":" in tail_line
            or "|" in tail_line
        ):
            continue
        candidate_index: int = _next_content_index(rebuilt, next_start, max_lookahead=3)
        if candidate_index < 0 or candidate_index > next_end:
            continue
        head_line: str = rebuilt[candidate_index].strip()
        if (
            not head_line
            or len(head_line) > 120
            or "|" in head_line
            or head_line.endswith(("：", ":"))
            or NEW_SECTION_RE.match(head_line)
            or PAGE_MARKER_RE.match(head_line)
        ):
            continue
        if not re.match(r"[\u4e00-\u9fa5A-Za-z0-9]", head_line):
            continue
        # 唯一性：下页首个内容行之后紧邻的仍是非空内容行时，判断是否存在第二个可接候选
        second_index: int = _next_content_index(rebuilt, candidate_index + 1, max_lookahead=1)
        if second_index >= 0 and 0 <= second_index <= next_end:
            second_line: str = rebuilt[second_index].strip()
            if second_line and re.match(r"[\u4e00-\u9fa5]", second_line) and not NEW_SECTION_RE.match(second_line):
                logger.info("断点还原：下页存在多个可接段落（%s / %s），按歧义放弃", head_line[:20], second_line[:20])
                continue
        merged: str = tail_line + head_line
        if len(merged) > 200 or not re.search(r"[\u4e00-\u9fa5]", merged):
            continue
        rebuilt[last_index] = merged
        rebuilt[candidate_index] = ""
        consumed.add(candidate_index)
        points.append(
            _make_point(
                break_type="T3",
                fragments=[tail_line[-20:], head_line[:20]],
                restored=merged,
                page_range=f"{prev_page_no}-{next_page_no}",
                field_hint="",
                source=source,
                evidence="medium",
            )
        )
    return rebuilt, points


def reflow_two_column_blocks(
    blocks: List[Tuple[float, float, float, float, str]],
) -> Optional[str]:
    """T4：双栏版面按「左栏读完再读右栏」重排（只处理明确的双栏页）

    :param blocks: 文本块坐标与内容 [(x0, y0, x1, y1, text), ...]
    :return: 重排后的文本；不是双栏页返回 None（调用方保留原抽取结果）
    """
    rows: List[Tuple[float, float, float, float, str]] = [
        (x0, y0, x1, y1, text.strip())
        for (x0, y0, x1, y1, text) in blocks
        if text and text.strip()
    ]
    if len(rows) < 8:
        return None
    page_right: float = max(row[2] for row in rows)
    mid: float = page_right / 2.0
    tolerance: float = page_right * 0.04
    left: List[Tuple[float, float, float, float, str]] = [r for r in rows if r[2] <= mid + tolerance]
    right: List[Tuple[float, float, float, float, str]] = [r for r in rows if r[0] >= mid - tolerance]
    crossing: List[Tuple[float, float, float, float, str]] = [
        r for r in rows if not (r[2] <= mid + tolerance) and not (r[0] >= mid - tolerance)
    ]
    if len(left) < 3 or len(right) < 3:
        return None
    if len(crossing) > 1:
        return None
    # 左右栏不得水平交叠，否则不是真正的双栏
    if max(r[2] for r in left) > min(r[0] for r in right):
        return None
    # 通栏块（标题/分隔段落）按 y 与左栏合并排序，避免被丢弃
    ordered: List[Tuple[float, float, float, float, str]] = sorted(left + crossing, key=lambda r: r[1]) + sorted(
        right, key=lambda r: r[1]
    )
    texts: List[str] = [r[4] for r in ordered]
    if sum(1 for t in texts if len(t) > 400) > 3:
        return None
    return "\n".join(texts)


def restore_text(
    text: str,
    channel: str = "pdf",
    strict: bool = False,
) -> Tuple[str, List[Dict[str, Any]]]:
    """断点还原统一入口：返回 (还原后文本, 还原位点清单)

    channel: pdf / docx / ocr
    strict: 严格模式（OCR 通道使用）——关闭行内拼接、要求还原值足够长，降低 OCR 噪声误拼风险
    """
    if not isinstance(text, str) or not text.strip():
        return text, []
    if channel == "ocr":
        if not _env_on("CONTINUITY_RESTORE_OCR"):
            return text, []
    elif channel == "docx":
        if not _env_on("CONTINUITY_RESTORE_DOCX"):
            return text, []
    else:
        if not _env_on("CONTINUITY_RESTORE_PDF"):
            return text, []
    lines: List[str] = text.split("\n")
    consumed: Set[int] = set()
    points: List[Dict[str, Any]] = []
    # DOCX 行内拆分（单元格内多段被空格连接）；OCR 严格模式不做行内拼接
    if channel == "docx" and not strict and _env_on("CONTINUITY_RESTORE_INLINE"):
        for index, line in enumerate(lines):
            new_line, inline_points = _restore_inline_split(line, "", channel)
            if inline_points:
                lines[index] = new_line
                points.extend(inline_points)
    # T1 折行（行末片段 + 纯片段行）
    lines, wrapped_points = restore_wrapped_lines(lines, channel, consumed)
    if strict:
        # OCR 噪声大：只保留还原值足够长（>=10）的位点，短片段拼接一律不认，避免误拼
        wrapped_points = [
            point for point in wrapped_points if len(str(point.get("restoredValue", ""))) >= 10
        ]
    points.extend(wrapped_points)
    # T2 跨页续表（仅按页提取的 PDF 文本有页标记）
    if channel in ("pdf", "ocr"):
        lines, page_points = restore_page_continuation(lines, consumed, channel)
        points.extend(page_points)
    # T3 段落跨页断裂
    if channel in ("pdf", "ocr") and _env_on("CONTINUITY_RESTORE_PARAGRAPH"):
        lines, paragraph_points = restore_paragraph_continuation(lines, consumed, channel)
        points.extend(paragraph_points)
    if len(points) > MAX_RESTORE_POINTS:
        logger.warning(
            "断点还原点数 %d 超过阈值 %d，判定为版面异常/抽取通道异常，整体放弃还原",
            len(points),
            MAX_RESTORE_POINTS,
        )
        return text, []
    for point in points:
        logger.info(
            "断点还原：type=%s page=%s fragments=%s restored=%s source=%s",
            point.get("breakType"),
            point.get("pageRange"),
            point.get("fragments"),
            point.get("restoredValue"),
            point.get("source"),
        )
    return "\n".join(lines), points

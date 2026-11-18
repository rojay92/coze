"""报告表格行记录与页码口径辅助工具

职责：
1. `render_table_rows()`：把表格网格（page/headers/rows）渲染成「一行一条、带列名、带页码」的行记录，
   供一致性审核按「行 + 单元格」判定字段归属，避免文本层行拼接把相邻两行的单元格值当成同一字段；
2. `normalize_pages_to_printed()`：把条目里的「第N页」（PDF 物理全局页）换算为报告印刷页码，
   与页脚印刷页、格式审核共用同一口径，避免出现「页脚第2页、条目第4页」的自相矛盾。

设计约束：
- 全部为纯函数，任何异常只记日志并降级返回已生成内容，绝不抛出；
- 输出有字符与行数上限，避免把整张大表塞进模型输入。
"""
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 行记录上限：行数与总字符双限制，超出即截断并标注
MAX_ROWS = 120
MAX_CELL_CHARS = 40
MAX_BLOCK_CHARS = 6000

_PAGE_TEXT_RE = re.compile(r"第\s*(\d+)\s*页")
_WS_RE = re.compile(r"\s+")


def _cell(value: Any, limit: int = MAX_CELL_CHARS) -> str:
    """单元格值归一：压空白、截断超长内容"""
    text = str(value if value is not None else "").strip()
    text = _WS_RE.sub(" ", text)
    if limit > 0 and len(text) > limit:
        text = text[:limit] + "…"
    return text


def _labels(headers: List[Any], width: int) -> List[str]:
    """列名归一：缺失列名用「列i」占位，保证每个单元格都有归属说明"""
    labels: List[str] = []
    for index in range(width):
        raw = headers[index] if index < len(headers) else ""
        label = _cell(raw, limit=16)
        labels.append(label or f"列{index + 1}")
    return labels


def render_table_rows(tables: Any, max_rows: int = MAX_ROWS, max_chars: int = MAX_BLOCK_CHARS) -> str:
    """把表格网格渲染为「一行一条」的行记录文本

    每行形如：`[页3 行2] 检测项目=细度 | 参数=45μm筛筛余量 | 技术要求=≥5.0 | 检测结果=9.6 | 单项判定=符合`

    渲染要点：
    - 同一行的多个单元格用 ` | ` 连接、以列名做前缀，使「值与所属检测项目同处一行」；
    - 不同行独立成行（换行分隔），模型可据此判定「两处取值是否属于同一行」；
    - 非空单元格少于 2 个的行（多为跨页残留、表头重复）跳过，减少噪声；
    - 超过行数/字符上限即截断并追加说明。
    """
    lines: List[str] = []
    if not isinstance(tables, list):
        return ""
    total_chars = 0
    truncated = False
    for table in tables:
        if truncated:
            break
        if not isinstance(table, dict):
            continue
        page = table.get("page")
        page_no = int(page) if isinstance(page, int) and page > 0 else 0
        raw_headers = table.get("headers")
        headers: List[Any] = list(raw_headers) if isinstance(raw_headers, list) else []
        raw_rows = table.get("rows")
        rows: List[Any] = list(raw_rows) if isinstance(raw_rows, list) else []
        for row_index, row in enumerate(rows, start=1):
            if not isinstance(row, list):
                continue
            cells = [_cell(item) for item in row]
            labels = _labels(headers, len(cells))
            pairs = [f"{labels[i]}={cells[i]}" for i in range(len(cells)) if cells[i]]
            if len(pairs) < 2:
                continue
            prefix = f"[页{page_no} 行{row_index}]" if page_no else f"[行{row_index}]"
            line = f"{prefix} " + " | ".join(pairs)
            if len(lines) >= max_rows or total_chars + len(line) > max_chars:
                truncated = True
                break
            lines.append(line)
            total_chars += len(line) + 1
    if not lines:
        return ""
    if truncated:
        lines.append("（表格行记录已达上限，后续行省略）")
    return "\n".join(lines)


def printed_page_map(parts_status: Any) -> Dict[int, int]:
    """构建「PDF 物理全局页 → 报告印刷页」映射

    parts_status.parts 每项含 offset（该份之前的累计物理页数）、pages、printedStart/printedEnd。
    物理页 g 落在第 i 份的区间 (offset, offset+pages] 内时，印刷页 = printedStart + (g - offset - 1)。
    printedStart 缺失/非法时不建立该份映射（保持物理页，不做臆测）。
    """
    mapping: Dict[int, int] = {}
    if not isinstance(parts_status, dict):
        return mapping
    parts = parts_status.get("parts")
    if not isinstance(parts, list):
        return mapping
    for part in parts:
        if not isinstance(part, dict):
            continue
        offset = part.get("offset")
        pages = part.get("pages")
        printed_start = part.get("printedStart")
        if not isinstance(offset, int) or not isinstance(pages, int) or pages <= 0:
            continue
        if not isinstance(printed_start, int) or printed_start <= 0:
            continue
        for local_index in range(pages):
            physical = offset + local_index + 1
            printed = printed_start + local_index
            if printed > 0:
                mapping[physical] = printed
    return mapping


def normalize_pages_to_printed(text: str, page_map: Optional[Dict[int, int]]) -> str:
    """把文本里的「第N页」（物理页）改写为印刷页码，仅当两者不同且映射确定时替换"""
    raw = text if isinstance(text, str) else ""
    if not raw or not isinstance(page_map, dict) or not page_map:
        return raw

    def _replace(match: "re.Match[str]") -> str:
        physical = int(match.group(1))
        printed = page_map.get(physical)
        if not printed or printed == physical:
            return match.group(0)
        return f"第{printed}页"

    try:
        return _PAGE_TEXT_RE.sub(_replace, raw)
    except Exception as error:  # noqa: BLE001 - 页码归一失败不应影响审核结论
        logger.warning("页码口径归一失败（保留原页码）：%s", error)
        return raw


def build_table_rows_block(tables: Any) -> str:
    """渲染并包装为带说明的模型输入块；无表格时返回空串"""
    rows = render_table_rows(tables)
    if not rows:
        return ""
    header = (
        "【表格行记录（按行列坐标还原，一行一条；判定字段归属以本块为准）】\n"
        "说明：同一行的多个单元格用「 | 」连接并带列名；不同行分属不同检测项目，"
        "不得把相邻两行的取值当成同一字段的两处取值。\n"
    )
    return header + rows + "\n"


_ROW_LINE_PAGE_RE = re.compile(r"^\[页\s*(\d+)\s*行\s*(\d+)\]")


def attach_table_rows(chunks: List[Dict[str, Any]], rows_text: str) -> None:
    """把「行记录」按页码挂到各分片上，供分片扫描时随分片正文一起送模型

    行记录形如 `[页3 行2] 检测项目=细度 | 参数=45μm筛筛余量 | 技术要求=≥5.0 | ...`；
    分片带 page_start/page_end（无页标记时是估算页），落在区间内的行记录挂到该分片。
    页码无法解析的行记录不挂载（避免把无关行混入分片，宁可少给上下文）。
    """
    text = str(rows_text or "")
    if not text.strip() or not isinstance(chunks, list):
        return
    rows_by_page: Dict[int, List[str]] = {}
    for line in text.splitlines():
        line_text = line.strip()
        if not line_text:
            continue
        matched = _ROW_LINE_PAGE_RE.match(line_text)
        if not matched:
            continue
        try:
            page_no = int(matched.group(1))
        except (TypeError, ValueError):
            continue
        rows_by_page.setdefault(page_no, []).append(line_text)

    if not rows_by_page:
        return

    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        page_start = chunk.get("page_start")
        page_end = chunk.get("page_end")
        if not isinstance(page_start, int) or not isinstance(page_end, int):
            continue
        picked: List[str] = []
        for page_no in range(max(1, page_start), max(page_start, page_end) + 1):
            picked.extend(rows_by_page.get(page_no, []))
        if picked:
            chunk["table_rows"] = "\n".join(picked)
    logger.info("表格行记录已按页码挂载到分片: 页数=%d", len(rows_by_page))

"""表格网格还原（坐标聚类 → 单元格矩阵 → Markdown 视图 / 结构化取数）

背景：PDF 文字层没有表格结构，按视觉行拼接成纯文本后，窄列、单元格内上下双值、合并单元格
会互相插位（实测：检测结果表「325/325」被拆走，模型只能看到「符合」，于是误判「结果列无实测数值」）。

本模块用 pymupdf 的文字块坐标做两件事：
1. `render_page_table_view`：把表格页还原成 Markdown 表格，追加到送模文本，让模型直接看到列边界；
2. `find_row_cells` / `result_column_value`：按「序号 + 检测项目」锚定行，直接取「检测结果」列的单元格
   值（多试件值合并成 "325/325"），供审核做数值回查，不再靠模型在裸文本里找值。

设计原则：宁可少合并、不制造假数据。合并单元格仅做「同列上下同值夹逼填充」与「续行合并」，
不对结果列做任何猜测性填充。
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 行聚类容差（pt）：小于该值视为同一视觉行
TABLE_ROW_TOL: float = 3.0
# 列切分间隙（pt）：行内相邻文字块间隙大于该值视为不同列
TABLE_COL_GAP: float = 8.0
# 同一单元格内相邻词的合并间隙（pt）：中文词间距通常 < 3pt，跨列间隙通常 > 8pt
WORD_JOIN_GAP: float = 3.0
# 列聚类容差（pt）：单元格左边界相差小于该值视为同一列
TABLE_COL_CLUSTER_TOL: float = 10.0
# 识别为表格的最小列数 / 最小行数
TABLE_MIN_COLS: int = 3
TABLE_MIN_ROWS: int = 2
# 单页最多渲染的表格数、单元格行数上限（控制送模体积）
TABLE_MAX_PER_PAGE: int = 2
TABLE_MAX_ROWS: int = 32

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")
_HEADER_HINTS: Tuple[str, ...] = (
    "序号",
    "检测项目",
    "检测参数",
    "技术要求",
    "检测结果",
    "实测值",
    "单项判定",
    "判定",
    "单位",
)
_RESULT_HEADER_HINTS: Tuple[str, ...] = ("检测结果", "实测值", "检验结果", "结果")
_JUDGE_HEADER_HINTS: Tuple[str, ...] = ("单项判定", "判定", "结论", "评定")


class TableGrid:
    """一页中的一张表格：cells[row][col] 为单元格文本，空字符串表示该格为空"""

    def __init__(self, rows: int, cols: int) -> None:
        self.cells: List[List[str]] = [["" for _ in range(cols)] for _ in range(rows)]
        self.rows: int = rows
        self.cols: int = cols

    def is_empty(self) -> bool:
        return not any(any(cell for cell in row) for row in self.cells)

    def header_row(self) -> int:
        """返回表头行号：首个命中表头关键词最多的行；未命中返回 0"""
        best_index: int = 0
        best_score: int = 0
        for index, row in enumerate(self.cells):
            joined: str = " ".join(cell for cell in row if cell)
            if not joined:
                continue
            score: int = sum(1 for hint in _HEADER_HINTS if hint in joined)
            if score > best_score:
                best_index, best_score = index, score
        return best_index if best_score >= 2 else 0

    def to_markdown(self) -> str:
        """渲染为 Markdown 表格；空表格返回空串"""
        if self.is_empty():
            return ""
        width: int = self.cols
        lines: List[str] = []
        header_index: int = self.header_row()
        header: List[str] = [
            (self.cells[header_index][col] or f"列{col + 1}").replace("|", "/").replace("\n", " ")
            for col in range(width)
        ]
        lines.append("| " + " | ".join(header) + " |")
        lines.append("| " + " | ".join(["---"] * width) + " |")
        for index, row in enumerate(self.cells):
            if index == header_index:
                continue
            rendered: List[str] = [
                (cell or "").replace("|", "/").replace("\n", " ") for cell in row
            ]
            if not any(rendered):
                continue
            lines.append("| " + " | ".join(rendered) + " |")
            if len(lines) > TABLE_MAX_ROWS + 2:
                lines.append("| ... |" + " | ".join([""] * (width - 1)) + " |")
                break
        return "\n".join(lines)


def _norm_cell(text: str) -> str:
    """单元格文本归一：合并空白、去首尾"""
    return re.sub(r"\s+", " ", str(text or "")).strip()


_CJK_RE = re.compile(r"[\u4e00-\u9fa5]")
_NO_SPACE_BEFORE: str = "，。、；：？！）】》%"
_NO_SPACE_AFTER: str = "（【《>=<≥≤±"


def _needs_space(previous: str, current: str) -> bool:
    """两个相邻词拼接时是否需要空格（中文之间不加，英文之间加）"""
    if not previous or not current:
        return False
    if _CJK_RE.match(previous[-1]) and _CJK_RE.match(current[0]):
        return False
    if current[0] in _NO_SPACE_BEFORE or previous[-1] in _NO_SPACE_AFTER:
        return False
    return True


def _join_words(words: List[Any]) -> str:
    """把同一单元格内的词拼成文本"""
    pieces: List[str] = []
    for word in words:
        text: str = str(word[4] or "").strip()
        if not text:
            continue
        if pieces and _needs_space(pieces[-1], text):
            pieces.append(" ")
        pieces.append(text)
    return _norm_cell("".join(pieces))


def _unit_from_words(words: List[Any]) -> Tuple[float, float, float, float, str]:
    xs0: List[float] = [float(word[0]) for word in words]
    ys0: List[float] = [float(word[1]) for word in words]
    xs1: List[float] = [float(word[2]) for word in words]
    ys1: List[float] = [float(word[3]) for word in words]
    return (min(xs0), min(ys0), max(xs1), max(ys1), _join_words(words))


def _page_units(page: Any) -> List[Tuple[float, float, float, float, str]]:
    """把页面拆成「视觉单元」（x0, y0, x1, y1, text）

    优先用 words（词级坐标）：同一单元格内的词按 3pt 以内的间隙合并，不同单元格不会被粘到一起；
    blocks 会把同一视觉行相邻单元格合并成一个块（实测表头会整行粘成一格），只在 words 不可用时兜底。
    """
    units: List[Tuple[float, float, float, float, str]] = []
    try:
        words: List[Any] = page.get_text("words") or []
    except Exception:  # noqa: BLE001
        words = []
    if words:
        groups: Dict[Tuple[int, int], List[Any]] = {}
        for word in words:
            if len(word) < 8:
                continue
            try:
                key: Tuple[int, int] = (int(word[5]), int(word[6]))
            except (TypeError, ValueError):
                continue
            groups.setdefault(key, []).append(word)
        for key in groups:
            ordered: List[Any] = sorted(groups[key], key=lambda item: float(item[0]))
            cluster: List[Any] = [ordered[0]]
            for word in ordered[1:]:
                if float(word[0]) - float(cluster[-1][2]) <= WORD_JOIN_GAP:
                    cluster.append(word)
                else:
                    units.append(_unit_from_words(cluster))
                    cluster = [word]
            units.append(_unit_from_words(cluster))
        return [unit for unit in units if unit[4]]
    return _page_units_from_blocks(page)


def _page_units_from_blocks(page: Any) -> List[Tuple[float, float, float, float, str]]:
    """blocks 兜底：单元格内换行按行均分高度拆开，避免两行数值被当成一个单元格"""
    units: List[Tuple[float, float, float, float, str]] = []
    try:
        blocks: List[Any] = page.get_text("blocks") or []
    except Exception:  # noqa: BLE001
        return units
    for block in blocks:
        if len(block) < 7 or int(block[6]) != 0:
            continue
        try:
            x0: float = float(block[0])
            y0: float = float(block[1])
            x1: float = float(block[2])
            y1: float = float(block[3])
        except (TypeError, ValueError, IndexError):
            continue
        raw_text: str = str(block[4] or "")
        lines: List[str] = [line.strip() for line in raw_text.split("\n") if line.strip()]
        if not lines:
            continue
        if len(lines) == 1:
            units.append((x0, y0, x1, y1, lines[0]))
            continue
        line_height: float = (y1 - y0) / float(len(lines))
        for index, line in enumerate(lines):
            units.append((x0, y0 + line_height * index, x1, y0 + line_height * (index + 1), line))
    return units


def _cluster_rows(units: List[Tuple[float, float, float, float, str]]) -> List[List[Tuple[float, float, float, float, str]]]:
    """按 y 中心聚类成视觉行"""
    if not units:
        return []
    heights: List[float] = [unit[3] - unit[1] for unit in units if unit[3] > unit[1]]
    median_height: float = sorted(heights)[len(heights) // 2] if heights else 10.0
    tol: float = max(TABLE_ROW_TOL, min(median_height * 0.6, 6.0))
    ordered: List[Tuple[float, float, float, float, str]] = sorted(
        units, key=lambda unit: ((unit[1] + unit[3]) / 2.0, unit[0])
    )
    rows: List[List[Tuple[float, float, float, float, str]]] = []
    anchor: float = 0.0
    for unit in ordered:
        center: float = (unit[1] + unit[3]) / 2.0
        if not rows or abs(center - anchor) > tol:
            rows.append([unit])
            anchor = center
        else:
            rows[-1].append(unit)
    return rows


def _cluster_columns(units: List[Tuple[float, float, float, float, str]]) -> List[float]:
    """全局列聚类：按文字块的水平中心聚成一列，返回各列 x 中心（升序）

    不用「行内间隙切分」：窄列（如检测结果列）的文字到下一列文字的间隙可能只有几 pt，
    按间隙切会把相邻列并成一列（表头尤其明显）。按水平中心聚类对列宽差异更稳健。
    """
    centers: List[float] = []
    for x0, _y0, x1, _y1, text in units:
        if not _norm_cell(text):
            continue
        centers.append((x0 + x1) / 2.0)
    if not centers:
        return []
    centers.sort()
    columns: List[List[float]] = [[centers[0]]]
    for center in centers[1:]:
        if center - columns[-1][-1] <= TABLE_COL_CLUSTER_TOL:
            columns[-1].append(center)
        else:
            columns.append([center])
    return [sum(group) / float(len(group)) for group in columns]


def _cell_text_from_words(page_words: List[Any], bbox: Any) -> str:
    """按单元格 bbox 收集词并拼成文本；单元格内多行用 "/" 连接（多试件值）"""
    try:
        x0: float = float(bbox[0])
        y0: float = float(bbox[1])
        x1: float = float(bbox[2])
        y1: float = float(bbox[3])
    except (TypeError, ValueError, IndexError):
        return ""
    inside: List[Any] = []
    for word in page_words:
        try:
            center_x: float = (float(word[0]) + float(word[2])) / 2.0
            center_y: float = (float(word[1]) + float(word[3])) / 2.0
        except (TypeError, ValueError, IndexError):
            continue
        if x0 - 1.0 <= center_x <= x1 + 1.0 and y0 - 1.0 <= center_y <= y1 + 1.0:
            inside.append(word)
    if not inside:
        return ""
    inside.sort(key=lambda word: (float(word[1]), float(word[0])))
    line_groups: List[List[Any]] = []
    for word in inside:
        if line_groups and abs(float(word[1]) - float(line_groups[-1][-1][1])) <= 3.0:
            line_groups[-1].append(word)
        else:
            line_groups.append([word])
    texts: List[str] = [_join_words(group) for group in line_groups]
    texts = [text for text in texts if text]
    return "/".join(texts)


def _cluster_values(values: List[float], tol: float) -> List[float]:
    """一维聚类：返回各簇中心（升序）"""
    if not values:
        return []
    ordered: List[float] = sorted(values)
    groups: List[List[float]] = [[ordered[0]]]
    for value in ordered[1:]:
        if value - groups[-1][-1] <= tol:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [sum(group) / float(len(group)) for group in groups]


def _fill_bounds(values: List[float], count: int) -> List[float]:
    """把一组单元格边界补齐成 count+1 条栅格边界

    合并单元格会「吃掉」内部边界（跨两行的格子只有外框），这时按等分网格补齐，
    并把已有边界吸附到最近网格线（容差 30% 格距），保证行列数与表格识别结果一致。
    """
    if count <= 0:
        return []
    raw: List[float] = sorted(set(round(value, 2) for value in values))
    if len(raw) < 2:
        return []
    if len(raw) == count + 1:
        return raw
    start: float = raw[0]
    end: float = raw[-1]
    step: float = (end - start) / float(count)
    tolerance: float = max(step * 0.3, 0.5)
    bounds: List[float] = [start]
    for index in range(1, count + 1):
        target: float = start + step * index
        nearest: float = min(raw, key=lambda value: abs(value - target))
        bounds.append(nearest if abs(nearest - target) <= tolerance else target)
    for index in range(1, len(bounds)):
        if bounds[index] <= bounds[index - 1]:
            bounds[index] = bounds[index - 1] + step
    return bounds


def _grids_from_find_tables(page: Any) -> List[TableGrid]:
    """优先用 pymupdf 表格识别（有线表格最准），再按栅格边界用 words 回填单元格文本

    为什么不用 `table.cells` 索引推行列：该列表是「按列、去 None」的，长度不等于行×列；
    也不用 `extract()` 的文本：它会按 PDF 绘制顺序拼接（实测「-2.9」被拆成「2 9 / - .」）。
    做法：行列数取表格识别结果，栅格边界由单元格 bbox 边界补齐，文本按坐标回填。
    """
    grids: List[TableGrid] = []
    finder = getattr(page, "find_tables", None)
    if not callable(finder):
        return grids
    try:
        found: Any = finder()
    except Exception:  # noqa: BLE001
        return grids
    tables: Any = getattr(found, "tables", None) or []
    try:
        page_words: List[Any] = page.get_text("words") or []
    except Exception:  # noqa: BLE001
        page_words = []
    for table in tables[:TABLE_MAX_PER_PAGE]:
        try:
            row_count: int = int(getattr(table, "row_count", 0) or 0)
            col_count: int = int(getattr(table, "col_count", 0) or 0)
            raw_cells: List[Any] = list(getattr(table, "cells", None) or [])
        except (TypeError, ValueError):
            continue
        if row_count < TABLE_MIN_ROWS or col_count < TABLE_MIN_COLS:
            continue
        boxes: List[Tuple[float, float, float, float]] = []
        for cell in raw_cells:
            if cell is None:
                continue
            try:
                boxes.append((float(cell[0]), float(cell[1]), float(cell[2]), float(cell[3])))
            except (TypeError, ValueError, IndexError):
                continue
        if not boxes:
            continue
        row_bounds: List[float] = _fill_bounds(
            [box[1] for box in boxes] + [box[3] for box in boxes], row_count
        )
        col_bounds: List[float] = _fill_bounds(
            [box[0] for box in boxes] + [box[2] for box in boxes], col_count
        )
        if len(row_bounds) != row_count + 1 or len(col_bounds) != col_count + 1:
            continue
        grid: TableGrid = TableGrid(row_count, col_count)
        for row_index in range(row_count):
            for col_index in range(col_count):
                rect: Tuple[float, float, float, float] = (
                    col_bounds[col_index],
                    row_bounds[row_index],
                    col_bounds[col_index + 1],
                    row_bounds[row_index + 1],
                )
                grid.cells[row_index][col_index] = _cell_text_from_words(page_words, rect)
        if grid.is_empty():
            continue
        grids.append(_postprocess_grid(grid))
    return grids


def _postprocess_grid(grid: TableGrid) -> TableGrid:
    """矩阵后处理：续行合并（多试件双行值 → 325/325）+ 同值夹逼填充

    合并优先级：先并入「上一行」（栅格通道：合并单元格吃掉中间行，只剩结果列有值），
    再看「下一行」（词序通道：数值行被排到项目行之前）。合并只认「整行只有一个数值」的行，
    不会把不同项目的数值串到一起。
    """
    merged: List[List[str]] = []
    for row_index, row in enumerate(grid.cells):
        non_empty: List[int] = [index for index, cell in enumerate(row) if cell]
        cell_is_number: bool = (
            len(non_empty) == 1 and bool(_NUMBER_RE.fullmatch(row[non_empty[0]].strip() or ""))
        )
        if cell_is_number and merged:
            target: int = non_empty[0]
            previous: List[str] = merged[-1]
            previous_value: str = previous[target] if target < len(previous) else ""
            is_data_row: bool = not previous_value or bool(
                _NUMBER_RE.fullmatch(previous_value.strip() or "")
            )
            if is_data_row and sum(1 for cell in previous if cell) >= 2:
                previous[target] = (
                    f"{previous_value}/{row[target]}" if previous_value else row[target]
                )
                continue
        if cell_is_number and row_index + 1 < grid.rows:
            target = non_empty[0]
            following: List[str] = grid.cells[row_index + 1]
            if (
                sum(1 for cell in following if cell) >= 2
                and _NUMBER_RE.fullmatch(following[target].strip() or "")
            ):
                following[target] = f"{row[target]}/{following[target]}"
                continue
        merged.append(list(row))
    grid.cells = merged
    grid.rows = len(merged)
    for col in range(grid.cols):
        for row_index in range(1, grid.rows - 1):
            if grid.cells[row_index][col]:
                continue
            above: str = grid.cells[row_index - 1][col]
            below: str = grid.cells[row_index + 1][col]
            if above and above == below:
                grid.cells[row_index][col] = above
    return grid


def _grid_from_coordinates(page: Any) -> Optional[TableGrid]:
    """坐标聚类兜底（无框线/识别失败的表格）：把整页文字聚成行与列"""
    units: List[Tuple[float, float, float, float, str]] = _page_units(page)
    if not units:
        return None
    rows_units: List[List[Tuple[float, float, float, float, str]]] = _cluster_rows(units)
    if len(rows_units) < TABLE_MIN_ROWS:
        return None
    columns: List[float] = _cluster_columns(units)
    if len(columns) < TABLE_MIN_COLS:
        return None
    grid: TableGrid = TableGrid(len(rows_units), len(columns))
    for row_index, row_units in enumerate(rows_units):
        for unit in row_units:
            text: str = _norm_cell(unit[4])
            if not text:
                continue
            center: float = (unit[0] + unit[2]) / 2.0
            col_index: int = min(range(len(columns)), key=lambda idx: abs(columns[idx] - center))
            if grid.cells[row_index][col_index]:
                grid.cells[row_index][col_index] = f"{grid.cells[row_index][col_index]} {text}".strip()
            else:
                grid.cells[row_index][col_index] = text
    if grid.is_empty():
        return None
    return _postprocess_grid(grid)


def build_page_grids(page: Any) -> List[TableGrid]:
    """还原一页中的表格（优先表格识别，兜底坐标聚类）"""
    grids: List[TableGrid] = _grids_from_find_tables(page)
    if grids:
        return grids
    fallback: Optional[TableGrid] = _grid_from_coordinates(page)
    return [fallback] if fallback is not None else []


def build_page_grid(page: Any) -> Optional[TableGrid]:
    """还原一页中的第一张表格；不像表格时返回 None"""
    grids: List[TableGrid] = build_page_grids(page)
    return grids[0] if grids else None


def render_page_table_view(page: Any) -> str:
    """生成单页表格的 Markdown 视图（最多 TABLE_MAX_PER_PAGE 张）；无表格时返回空串"""
    views: List[str] = []
    for grid in build_page_grids(page):
        header_index: int = grid.header_row()
        header_text: str = " ".join(cell for cell in grid.cells[header_index] if cell)
        if sum(1 for hint in _HEADER_HINTS if hint in header_text) < 2:
            continue
        rendered: str = grid.to_markdown()
        if rendered:
            views.append(rendered)
    return "\n\n".join(views)


def _header_cells(grid: TableGrid) -> List[str]:
    """表头单元格文本列表（列顺序）"""
    index: int = grid.header_row()
    return [cell for cell in grid.cells[index]]


def _find_column(grid: TableGrid, hints: Tuple[str, ...]) -> int:
    """按表头关键词定位列号；未命中返回 -1"""
    headers: List[str] = _header_cells(grid)
    for col, text in enumerate(headers):
        for hint in hints:
            if hint and hint in text:
                return col
    return -1


def find_row_cells(grid: TableGrid, keyword: str) -> Optional[Dict[str, str]]:
    """按「序号 + 检测项目」锚定表格行，返回 {表头: 值}

    行锚定优先匹配检测项目名（跨页续表、序号错位时仍能对上），避免依赖行号。
    """
    key: str = _norm_cell(keyword)
    if not key:
        return None
    headers: List[str] = _header_cells(grid)
    header_index: int = grid.header_row()
    for row_index in range(header_index + 1, grid.rows):
        row: List[str] = grid.cells[row_index]
        joined: str = " ".join(cell for cell in row if cell)
        if key not in joined:
            continue
        result: Dict[str, str] = {}
        for col, header in enumerate(headers):
            name: str = header or f"列{col + 1}"
            result[name] = row[col] if col < len(row) else ""
        return result
    return None


def result_column_value(grid: TableGrid, keyword: str) -> str:
    """取某行「检测结果」列的值（多试件值形如 325/325）；取不到返回空串"""
    result_col: int = _find_column(grid, _RESULT_HEADER_HINTS)
    if result_col < 0:
        return ""
    key: str = _norm_cell(keyword)
    if not key:
        return ""
    header_index: int = grid.header_row()
    for row_index in range(header_index + 1, grid.rows):
        joined: str = " ".join(cell for cell in grid.cells[row_index] if cell)
        if key in joined:
            return _norm_cell(grid.cells[row_index][result_col])
    return ""


def judge_column_value(grid: TableGrid, keyword: str) -> str:
    """取某行「单项判定」列的值；取不到返回空串"""
    judge_col: int = _find_column(grid, _JUDGE_HEADER_HINTS)
    if judge_col < 0:
        return ""
    key: str = _norm_cell(keyword)
    if not key:
        return ""
    header_index: int = grid.header_row()
    for row_index in range(header_index + 1, grid.rows):
        joined: str = " ".join(cell for cell in grid.cells[row_index] if cell)
        if key in joined:
            return _norm_cell(grid.cells[row_index][judge_col])
    return ""


_PAGE_BLOCK_VIEW_RE = re.compile(r"【第\s*(\d+)\s*页】")


def page_text_of(report_text: str, page_no: int) -> str:
    """从带「【第N页】」标记的全文里取某一页文本；无标记时返回全文"""
    text: str = report_text or ""
    if not text:
        return ""
    markers: List[Tuple[int, int, int]] = []
    for matched in _PAGE_BLOCK_VIEW_RE.finditer(text):
        try:
            markers.append((int(matched.group(1)), matched.start(), matched.end()))
        except (TypeError, ValueError):
            continue
    if not markers:
        return text
    for index, (page, _start, body_start) in enumerate(markers):
        if page != page_no:
            continue
        body_end: int = markers[index + 1][1] if index + 1 < len(markers) else len(text)
        return text[body_start:body_end]
    return ""


def numbers_in(text: str) -> List[str]:
    """抽取文本中的数字（保留小数与负号）"""
    return _NUMBER_RE.findall(text or "")


_REQUIREMENT_RE = re.compile(r"[≥≤<>±]\s*-?\d+(?:\.\d+)?")
_JUDGE_WORDS: Tuple[str, ...] = ("符合", "合格", "不合格", "不符合", "满足")


def row_numbers_in_text(text: str, keyword: str, window: int = 2) -> List[str]:
    """在纯文本里按项目名定位行，取该行与上下 window 行内的数字

    用于格式化审核的数值回查：文本层虽然列错位，但数值通常还在项目名附近几行内。
    排除技术要求列的比较值（≥300、±4.5 这类带比较符的数字）与序号本身。
    """
    key: str = _norm_cell(keyword)
    if not key:
        return []
    lines: List[str] = [line for line in (text or "").split("\n")]
    for index, line in enumerate(lines):
        if key not in line:
            continue
        start: int = max(0, index - window)
        end: int = min(len(lines), index + window + 1)
        fragment: str = "\n".join(lines[start:end])
        stripped: str = _REQUIREMENT_RE.sub(" ", fragment)
        found: List[str] = numbers_in(stripped)
        result: List[str] = [value for value in found if value.strip()]
        return result
    return []


_TABLE_VIEW_RE = re.compile(r"【第\s*(\d+)\s*页·表格视图】\n(.*?)(?=\n【第\s*\d+\s*页|\Z)", re.S)


def attach_table_views(chunks: List[Dict[str, Any]], views: Dict[str, str]) -> None:
    """把表格视图按页码挂到分片：分片扫描随正文送模型，字段抽取正文不含视图

    视图键可能是 str（页号字符串）或 int，统一归一成 int 页号后按分片页范围挂载。
    """
    if not isinstance(chunks, list) or not isinstance(views, dict) or not views:
        return
    normalized: Dict[int, str] = {}
    for raw_key, raw_view in views.items():
        try:
            page_no = int(str(raw_key).strip())
        except (TypeError, ValueError):
            continue
        view_text = str(raw_view or "").strip()
        if page_no > 0 and view_text:
            normalized[page_no] = view_text
    if not normalized:
        return

    attached = 0
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        page_start = chunk.get("page_start")
        page_end = chunk.get("page_end")
        if not isinstance(page_start, int) or not isinstance(page_end, int):
            continue
        picked: List[str] = []
        for page_no in range(max(1, page_start), max(page_start, page_end) + 1):
            view_text = normalized.get(page_no, "")
            if view_text:
                picked.append(f"【第{page_no}页·表格视图】\n{view_text}")
        if picked:
            chunk["table_view"] = "\n\n".join(picked)
            attached += 1
    if attached:
        logger.info("表格视图已按页码挂载到分片: 视图页数=%d, 涉及分片=%d", len(normalized), attached)


def split_table_views(text: str) -> Tuple[str, Dict[str, str]]:
    """把全文里的「【第N页·表格视图】」块抽出来，返回（剥离后的正文, {页号: 视图}）

    表格视图只给「格式审核」用：留在正文里会被字段抽取类节点误读（实测把表头「单位」当成检测项目），
    因此正文保持原样，视图单独随抽取质量一起下传，由格式审核按需拼接送模。
    """
    raw: str = text or ""
    if not raw or "表格视图" not in raw:
        return raw, {}
    views: Dict[str, str] = {}
    for matched in _TABLE_VIEW_RE.finditer(raw):
        page: str = matched.group(1)
        view: str = (matched.group(2) or "").strip()
        if not view:
            continue
        if page in views:
            views[page] = f"{views[page]}\n\n{view}"
        else:
            views[page] = view
    cleaned: str = _TABLE_VIEW_RE.sub("", raw)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, views

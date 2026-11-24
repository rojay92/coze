"""版式还原与表格结构化抽取辅助

职责：
1. `normalize_layout_text()`：还原两类版式假象，避免下游把「抽取丢失」误判成「内容没填」：
   - 标签与值被换行（含跨页）拆开：“线路长度：\\n5.2km”“（含\\n桥梁12座）”；
   - 括号内容被换行拆断：“（含 ）”这类跨行括号先合并再判断。
2. `extract_table_fields()`：把报告里的表格按「标签 → 值」结构化出来，供格式审核做
   「真缺失 / 假缺失」交叉校验（结构化有值 + 文本层为空 = 版式或抽取问题，不判不通过）。

设计要点：
- 只做可验证的还原（结尾是冒号/等号才承接下一行），不做“猜测性重排”，避免污染正文；
- 表格抽取失败一律返回空字典，不抛异常，调用方按“无结构化数据”降级处理。
"""
import difflib
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from io import BytesIO

import pymupdf
import openpyxl

from utils.file.file import File, FileOps
from graphs.nodes._extract_quality_helper import is_lone_label_line

logger = logging.getLogger(__name__)

# 标签结尾：冒号/等号（含全角），说明值被换行拆到了下一行
_LABEL_TAIL_RE = re.compile(r"(?:[:：=]|约为?|为|是|含|不包括|包括|共计|合计)\s*$")
# 缩进/列表起始、章节起始：出现时说明下一行是新的内容块，不能承接上一行标签
_NEXT_BLOCK_RE = re.compile(r"^(?:第[一二三四五六七八九十百零\d]+[章节篇条]|[（(]?[一二三四五六七八九十]+[）)、]|\d{1,2}\s*[.、)）](?!\d)|[-—•·])")
# 表格行分隔符（docx 解析结果用 " | " 连接同一行的多个单元格）
_ROW_SEP_RE = re.compile(r"\s*\|\s*")
# 纯数字短行（序号/页码单元格）：禁止与相邻行无分隔粘连，否则 1 + 199 会变成 1199
_NUMERIC_CELL_RE = re.compile(r"^\d{1,4}$")
# 可作为标签的最大长度（超过视为正文而非字段名）
_MAX_LABEL_LEN = 20
# 承接下一行作为值的最大长度（超过视为正文段落）
_MAX_VALUE_LEN = 30
# 页标记（扫描件 OCR 链路写入），跨页承接时保留标记
_PAGE_MARKER_RE = re.compile(r"【\s*第\s*\d+\s*页\s*】")

# ===== PDF 表格网格结构化（坐标确定，不依赖文本顺序） =====
# 逐页表格检测代价较高（约 0.5s/页），只对「命中章节关键词」或「存在多个孤标签行（文本顺序被打乱的信号）」的页执行
PDF_TABLE_KEYWORD_RE = re.compile(
    r"工程概况|基本情况|概况|仪器|设备|使用情况|签\s*字|检测依据|样品|目\s*录|主要技术|人员|参数|结论"
)
# 单份 PDF 最多解析多少页表格（成本闸门）
PDF_TABLE_MAX_PAGES = 30
# 无页标记时默认解析前多少页
PDF_TABLE_HEAD_PAGES = 12
# 页标记（带捕获组，用于从分页文本里切出「页码 + 该页正文」）
_PAGE_MARKER_CAPTURE_RE = re.compile(r"【\s*第\s*(\d+)\s*页\s*】")
# 表格单元格值/记录条数上限，避免结构化字段表无限膨胀
_GRID_MAX_VALUES = 40
# 目录/统计文件里这些表头是「标签-值」两列语义，按行配对而不是按列聚合
_GENERIC_KV_HEADERS = frozenset({"项目", "内容", "名称", "参数", "说明", "项目名称"})
_CJK_CLASS = r"\u4e00-\u9fa5"
# 「无框线/扫描件」表格回退：lines 策略识别不到时改用 text 策略（按文字对齐推断列），
# 但 text 策略对多栏正文也会误判，必须用表头关键词收口，且要求足够的行数与列数
_TEXT_GRID_LABEL_HINTS: Tuple[str, ...] = (
    "名称", "编号", "型号", "规格", "序号", "产地", "项目", "内容", "结果",
    "日期", "单位", "数量", "备注", "类别", "仪器", "设备", "参数", "标准", "结论",
)
_TEXT_GRID_MIN_ROWS = 2
_TEXT_GRID_MIN_COLS = 3


def _split_keep_markers(text: str) -> List[str]:
    """按换行切行，保留页标记所在行，便于后续判断是否可以跨页承接"""
    return text.split("\n")


def _can_take_value(label_line: str, next_line: str) -> bool:
    """判断下一行能否作为上一行标签的值被承接（保守规则，宁可合并失败也不误并段落）"""
    if not next_line or not next_line.strip():
        return False
    stripped = next_line.strip()
    if len(stripped) > _MAX_VALUE_LEN:
        return False
    if _PAGE_MARKER_RE.search(stripped):
        return False
    if _NEXT_BLOCK_RE.match(stripped):
        return False
    if "|" in stripped:
        return False
    # 下一行自己又是一个标签时说明两者是并列字段，不做承接
    if re.search(r"[:：]\s*$", stripped):
        return False
    if re.search(r"[:：].+\S", stripped):
        return False
    return True


_OPEN_BRACKET_RE = re.compile(r"[（(]")
_CLOSE_BRACKET_RE = re.compile(r"[）)]")


def _open_bracket_count(text: str) -> int:
    """统计未闭合的左括号数量（含中文/英文括号）"""
    return len(_OPEN_BRACKET_RE.findall(text)) - len(_CLOSE_BRACKET_RE.findall(text))


def _join_open_brackets(lines: List[str]) -> List[str]:
    """括号内容被换行拆开时逐行拼回（如「（含\\n桥梁12座）」）

    安全约束：遇到「纯数字短行」直接另起一行，不参与括号拼回。
    表格里序号/页码常被拆成单独一行的数字（如「1」「199」），一旦前面有未闭合括号，
    无分隔符拼接会把两行粘成「1199」，下游审核就会误报「序号 1199 异常」。
    """
    joined: List[str] = []
    buffer: str = ""
    for line in lines:
        stripped: str = line.strip()
        if buffer and _NUMERIC_CELL_RE.match(stripped):
            joined.append(buffer)
            buffer = ""
            joined.append(line)
            continue
        buffer = f"{buffer}{stripped}" if buffer else line
        if _open_bracket_count(buffer) > 0:
            continue
        joined.append(buffer)
        buffer = ""
    if buffer:
        joined.append(buffer)
    return joined


# 成对括号（括号内含可见内容），用于「配平感知」的换行规整
_PAIRED_BRACKET_RE = re.compile(r"[（(][^（）()]{1,300}[）)]")


def _normalize_bracket_newlines(text: str) -> str:
    """配平感知的括号换行规整

    只有「左右括号成对、且括号内去空白后非空」时才抹掉括号内的换行；
    括号内为空（如「（含 \\n）」）说明该处内容确实不在本抽取通道，保留原样，
    交抽取自检与二次核实处理，避免把「内容被抽到别处」的残缺文本洗成标准空括号，
    进而误导审核规则判成「空括号/空项」。
    """
    if not isinstance(text, str) or not text:
        return text if isinstance(text, str) else ""

    def _fix(matched: "re.Match[str]") -> str:
        raw: str = matched.group(0)
        inner: str = raw[1:-1]
        if not inner.strip():
            return raw
        return f"{raw[0]}{re.sub(r'[ \t]*\n+[ \t]*', '', inner)}{raw[-1]}"

    return _PAIRED_BRACKET_RE.sub(_fix, text)


def normalize_layout_text(text: str) -> str:
    """还原「标签-值被换行拆开」「括号内容被拆行」的版式假象

    只处理结尾为冒号/等号的标签行（有明确承接信号），括号行的合并也要求括号未闭合，
    避免把正常段落强行粘在一起。
    """
    if not isinstance(text, str) or not text.strip():
        return text if isinstance(text, str) else ""

    lines: List[str] = _split_keep_markers(text)
    merged: List[str] = []
    index: int = 0
    while index < len(lines):
        current: str = lines[index]
        # 标签-值跨行承接：当前行以冒号/等号结尾，下一行是短值
        while _LABEL_TAIL_RE.search(current or "") and index + 1 < len(lines):
            nxt: str = lines[index + 1]
            if not _can_take_value(current, nxt):
                break
            current = f"{current.rstrip()}{nxt.strip()}"
            index += 1
        merged.append(current)
        index += 1

    merged = _join_open_brackets(merged)
    result: str = "\n".join(merged)
    # 括号内容被换行拆断：只在「括号配平且括号内确有内容」时规整换行
    return _normalize_bracket_newlines(result)


def _pair_cells(cells: List[str], fields: Dict[str, List[str]]) -> None:
    """把一行单元格按相邻「标签 / 值」配对写入字段表（支持 标签,值,标签,值 的 4 列排布）"""
    cleaned: List[str] = [str(cell or "").strip() for cell in cells]
    position: int = 0
    while position + 1 < len(cleaned):
        label_raw: str = cleaned[position]
        value_raw: str = cleaned[position + 1]
        label: str = re.sub(r"[\s：:=]+$", "", label_raw)
        if label and value_raw and len(label) <= _MAX_LABEL_LEN and value_raw != label_raw:
            fields.setdefault(label, [])
            if value_raw not in fields[label]:
                fields[label].append(value_raw)
        position += 2


def _fields_from_docx(
    file_obj: File,
    tables_out: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, List[str]]:
    """docx 表格结构化：逐表逐行做标签-值配对"""
    fields: Dict[str, List[str]] = {}
    try:
        from docx import Document as _Document
        from docx.table import Table as _Table
    except ImportError:
        return fields
    content: bytes = FileOps.read_bytes(file_obj)
    document = _Document(BytesIO(content))
    for table in document.tables:
        if not isinstance(table, _Table):
            continue
        for row in table.rows:
            cells: List[str] = [cell.text.strip() for cell in row.cells]
            _pair_cells(cells, fields)
        if tables_out is not None:
            rows: List[List[str]] = [[cell.text.strip() for cell in row.cells] for row in table.rows]
            rows = [row for row in rows if any(row)]
            if rows:
                header: List[str] = rows[0] if len(rows) >= 2 and _looks_like_header(rows[0]) else []
                body: List[List[str]] = rows[1:] if header else rows
                tables_out.append({"page": 0, "headers": header, "rows": body})
    return fields


def _url_suffix(url: str) -> str:
    """取文件后缀：去查询串/锚点后转小写，避免对象存储 URL 带 `?sign=…` 时后缀判断失败"""
    raw: str = str(url or "").strip().split("?")[0].split("#")[0].lower()
    dot: int = raw.rfind(".")
    if dot < 0 or dot < raw.rfind("/"):
        return ""
    return raw[dot:]


def _fields_from_xlsx(
    file_obj: File,
    tables_out: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, List[str]]:
    """xlsx/xls 单元格直取：逐 sheet 逐行做标签-值配对（对象模型最可靠，不依赖版式与文本顺序）

    原始记录/台账类文件常以 Excel 提供（一行「标签 | 值」或多列表头），
    直接读单元格可彻底避免「文本层线性化把标签与值拆行」造成的字段错配。
    """
    fields: Dict[str, List[str]] = {}
    content: bytes = FileOps.read_bytes(file_obj)
    if not content:
        return fields
    workbook = openpyxl.load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows(values_only=True):
                cells: List[str] = [_clean_cell(cell) for cell in (row or ())]
                cells = [cell for cell in cells if cell]
                if not cells:
                    continue
                _pair_cells(cells, fields)
                if tables_out is not None:
                    tables_out.append({"page": 0, "headers": [], "rows": [list(cells)]})
    finally:
        workbook.close()
    return fields


def _fields_from_text(text: str) -> Dict[str, List[str]]:
    """文本层兜底：解析「标签：值」与「a | b | c | d」这类表格行"""
    fields: Dict[str, List[str]] = {}
    if not isinstance(text, str) or not text.strip():
        return fields
    for line in text.split("\n"):
        stripped: str = line.strip()
        if not stripped:
            continue
        if "|" in stripped:
            _pair_cells(_ROW_SEP_RE.split(stripped), fields)
            continue
        for matched in re.finditer(r"([\u4e00-\u9fa5A-Za-z]{2,20})\s*[:：]\s*([^，。；\n]{1,30})", stripped):
            label: str = matched.group(1).strip()
            value: str = matched.group(2).strip()
            if not label or not value:
                continue
            fields.setdefault(label, [])
            if value not in fields[label]:
                fields[label].append(value)
    return fields


def _clean_cell(cell: Any) -> str:
    """单元格文本归一：换行改为空格，并删掉中文字符之间的空格（水印/排版常把字拆开，如「唯 性编号」）

    注意：换行必须换成空格而不是直接删除——删掉会把两行的内容粘成一个数（如「1」+「199」→「1199」），
    下游审核会把拼接串当成报告里的真实编号，从而误报「编号异常」。
    """
    raw: str = str(cell or "").replace("\r", "").replace("\n", " ")
    raw = re.sub(rf"(?<=[{_CJK_CLASS}])\s+(?=[{_CJK_CLASS}])", "", raw)
    return raw.strip()


def _clean_header(cell: Any) -> str:
    """表头归一：去掉全部空白/冒号/等号，便于「唯 性编号」还原成「唯一性编号」"""
    return re.sub(r"[\s：:=/]+", "", _clean_cell(cell))


def _looks_like_header(row: List[str]) -> bool:
    """判断首行是否为表头：单元格都较短、不含冒号（冒号行是「标签：值」不是表头）"""
    cells: List[str] = [cell for cell in row if cell]
    if len(cells) < 2:
        return False
    if any(re.search(r"[:：]", cell) for cell in cells):
        return False
    return all(len(cell) <= 12 for cell in cells)


def _record_grid_table(
    tables_out: Optional[List[Dict[str, Any]]],
    page_no: int,
    headers: List[str],
    rows: List[List[str]],
) -> None:
    """把表格网格（表头 + 数据行）暂存下来，供字段候选装配做「一行一条」的结构化还原"""
    if tables_out is None or not rows:
        return
    tables_out.append({"page": page_no, "headers": list(headers), "rows": [list(row) for row in rows]})


def _merge_grid_rows(
    rows: List[List[Any]],
    fields: Dict[str, List[str]],
    page_no: int = 0,
    tables_out: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """把一张表格的网格（行×列，坐标来自 find_tables）写入字段表，返回写入的条目数

    两种表形分开处理：
    1. 「表头 + 数据行」：按列聚合（仪器名称 / 仪器型号 / 唯一性编号 …），
       由于值来自同一列，标签与值的配对由表头决定，不受文本行序影响；
       同时额外产出一条「表格记录:…」的整行记录，便于还原「一台设备一行」的语义。
    2. 「标签-值」两列表：按行配对（项目 → 内容）。
    """
    grid: List[List[str]] = [[_clean_cell(cell) for cell in row] for row in (rows or [])]
    grid = [row for row in grid if any(cell for cell in row)]
    if not grid:
        return 0
    header_mode: bool = len(grid) >= 2 and _looks_like_header(grid[0])
    if not header_mode:
        for row in grid:
            _pair_cells(row, fields)
        _record_grid_table(tables_out, page_no, [], grid)
        return len(grid)
    body: List[List[str]] = grid[1:]
    names: List[str] = [_clean_header(cell) for cell in grid[0]]
    valid_names: List[str] = [name for name in names if name]
    if len(valid_names) == 2 and names[0] in _GENERIC_KV_HEADERS:
        for row in body:
            _pair_cells(row, fields)
        _record_grid_table(tables_out, page_no, names, body)
        return len(body)
    added: int = 0
    for col, name in enumerate(names):
        if not name:
            continue
        bucket: List[str] = fields.setdefault(name, [])
        for row in body:
            if col >= len(row):
                continue
            value: str = row[col]
            if not value or value == name:
                continue
            if value not in bucket and len(bucket) < _GRID_MAX_VALUES:
                bucket.append(value)
                added += 1
    records: List[str] = []
    for row in body:
        pairs: List[str] = [
            f"{names[col]}={row[col]}"
            for col in range(len(row))
            if col < len(names) and names[col] and row[col]
        ]
        if pairs:
            records.append("；".join(pairs))
    if records:
        record_key: str = "表格记录:" + "/".join(valid_names[:4])
        record_bucket: List[str] = fields.setdefault(record_key, [])
        for record in records[:_GRID_MAX_VALUES]:
            if record not in record_bucket:
                record_bucket.append(record)
                added += 1
    _record_grid_table(tables_out, page_no, names, body)
    return added


def _pdf_table_page_numbers(text: str, page_count: int) -> List[int]:
    """从已抽取的分页文本中挑出「疑似表格页」页码（1-based），避免为检测表格重复解析 PDF

    命中信号：章节关键词（工程概况/仪器设备/检测依据…）或该页存在 ≥2 个孤标签行
    （孤标签 = 「标签：」后面没有值，说明该页文本被按行线性化、标签与值被拆散）。
    整本报告都没有信号时，退回解析前 PDF_TABLE_HEAD_PAGES 页（封面/概况/仪器通常在最前面）。
    """
    candidates: List[int] = []
    parts: List[str] = _PAGE_MARKER_CAPTURE_RE.split(text or "")
    if len(parts) > 1:
        for index in range(1, len(parts), 2):
            try:
                page_no: int = int(parts[index])
            except (TypeError, ValueError):
                continue
            body: str = parts[index + 1] if index + 1 < len(parts) else ""
            lone_labels: int = sum(1 for line in body.splitlines() if is_lone_label_line(line))
            if lone_labels >= 2 or PDF_TABLE_KEYWORD_RE.search(body):
                candidates.append(page_no)
    if not candidates:
        candidates = list(range(1, min(page_count, PDF_TABLE_HEAD_PAGES) + 1))
    picked: List[int] = []
    for page_no in candidates:
        if 1 <= page_no <= page_count and page_no not in picked:
            picked.append(page_no)
    return picked[:PDF_TABLE_MAX_PAGES]


def _usable_text_grid(rows: List[List[Any]]) -> bool:
    """text 策略结果的收口：必须是「多列 + 有表头语义」的网格，避免把多栏正文误判成表格

    lines 策略依赖矢量框线，扫描件/无框线表格识别不到；text 策略能按文字对齐推断列，
    但对双栏排版的正文也会给出网格，所以这里用「列数 + 表头关键词」双重收口。
    """
    grid: List[List[str]] = [[_clean_cell(cell) for cell in row] for row in (rows or [])]
    grid = [row for row in grid if any(cell for cell in row)]
    if len(grid) < _TEXT_GRID_MIN_ROWS:
        return False
    width: int = max(len(row) for row in grid)
    if width < _TEXT_GRID_MIN_COLS:
        return False
    header_cells: List[str] = [cell for cell in grid[0] if cell]
    if len(header_cells) < 2:
        return False
    header_joined: str = "".join(header_cells)
    return any(hint in header_joined for hint in _TEXT_GRID_LABEL_HINTS)


def _iter_page_grids(page: Any, strategy: str) -> List[List[List[Any]]]:
    """按指定策略读取单页的原始网格，异常时返回空列表"""
    try:
        tables = page.find_tables(strategy=strategy).tables
    except Exception as error:  # noqa: BLE001 - 单页识别失败不影响其它页
        logger.debug("表格识别失败（策略=%s）：%s", strategy, error)
        return []
    grids: List[List[List[Any]]] = []
    for table in tables or []:
        try:
            rows: List[List[Any]] = table.extract()
        except Exception as error:  # noqa: BLE001
            logger.debug("表格内容读取失败（策略=%s）：%s", strategy, error)
            continue
        if rows:
            grids.append(rows)
    return grids


def _fields_from_pdf_grid(
    file_obj: File,
    text: str,
    tables_out: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, List[str]]:
    """PDF 表格网格结构化：用 pymupdf 的表格识别拿「行列坐标」，再按表头/标签装配字段

    这是修复「坐标错乱」的关键：文本层按基线排序会把多行单元格压平成独立行
    （「钢卷尺」行的测试项目被排到上一行、签字表的「检测鉴定人」被排到数据行之后），
    而表格网格本身就带行列坐标，标签与值天然同行同列。

    策略：先 `lines`（矢量框线，最可靠）；某页没有产出任何字段时，再对同一页用 `text`
    策略回退（无框线表/扫描件），并以「多列 + 表头关键词」收口，避免多栏正文被误判。
    """
    fields: Dict[str, List[str]] = {}
    content: bytes = FileOps.read_bytes(file_obj)
    if not content:
        return fields
    document = pymupdf.open(stream=content, filetype="pdf")
    lines_pages: int = 0
    text_pages: int = 0
    page_numbers: List[int] = []
    try:
        page_numbers = _pdf_table_page_numbers(text, int(document.page_count))
        for page_no in page_numbers:
            page = document[page_no - 1]
            page_added: int = 0
            for rows in _iter_page_grids(page, "lines"):
                page_added += _merge_grid_rows(rows, fields, page_no, tables_out)
            if page_added:
                lines_pages += 1
                continue
            # lines 策略在该页一无所获：回退 text 策略（无框线表格/扫描件常见）
            for rows in _iter_page_grids(page, "text"):
                if not _usable_text_grid(rows):
                    continue
                added: int = _merge_grid_rows(rows, fields, page_no, tables_out)
                if added:
                    page_added += added
            if page_added:
                text_pages += 1
    finally:
        document.close()
    if lines_pages or text_pages:
        logger.info(
            "PDF 表格识别：lines 命中 %d 页，text 回退命中 %d 页（候选页 %d 页）",
            lines_pages,
            text_pages,
            len(page_numbers),
        )
    return {label: values for label, values in fields.items() if values}



def _merge_field_tables(
    primary: Dict[str, List[str]], secondary: Dict[str, List[str]]
) -> Dict[str, List[str]]:
    """合并两份字段表：primary（表格网格，可靠性更高）在前，secondary（文本层）补缺与补充候选值"""
    merged: Dict[str, List[str]] = {
        label: [str(value).strip() for value in (values or []) if str(value).strip()]
        for label, values in (primary or {}).items()
    }
    merged = {label: values for label, values in merged.items() if values}
    for label, values in (secondary or {}).items():
        clean: List[str] = [str(value).strip() for value in (values or []) if str(value).strip()]
        if not clean:
            continue
        bucket: List[str] = merged.setdefault(label, [])
        for value in clean:
            if value not in bucket and len(bucket) < _GRID_MAX_VALUES:
                bucket.append(value)
    return merged


def extract_table_fields(
    file_obj: Optional[File],
    text: str = "",
    tables_out: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, List[str]]:
    """抽取「标签 → 值」结构化字段表，供真假缺失交叉校验使用

    解析顺序：
    1. docx/xlsx：直接读文档表格或单元格（对象模型，列关联最可靠）；
    2. pdf：对疑似表格页做表格网格识别，按行列坐标装配（修复文本层线性化导致的标签/值错配）；
    3. 文本层：`标签：值` 与 `a | b | c | d` 行兜底，并为网格结果补充候选值。
    任何异常都只记录日志并返回已解析到的部分，绝不抛出。
    """
    grid_fields: Dict[str, List[str]] = {}
    text_fields: Dict[str, List[str]] = {}
    source: str = "none"
    if file_obj is not None:
        try:
            suffix: str = _url_suffix(str(file_obj.url or ""))
            if suffix in (".docx", ".doc"):
                grid_fields = _fields_from_docx(file_obj, tables_out)
                source = "docx-cell" if grid_fields else "none"
            elif suffix in (".xlsx", ".xls"):
                grid_fields = _fields_from_xlsx(file_obj, tables_out)
                source = "xlsx-cell" if grid_fields else "none"
            elif suffix == ".pdf":
                grid_fields = _fields_from_pdf_grid(file_obj, text, tables_out)
                source = "pdf-grid" if grid_fields else "none"
            else:
                source = "none"
        except Exception as error:  # noqa: BLE001 - 结构化抽取失败不应中断审核
            logger.warning("表格结构抽取失败，回退文本层解析：%s", error)
            grid_fields = {}
            source = "none"
    try:
        text_fields = _fields_from_text(text)
    except Exception as error:  # noqa: BLE001
        logger.warning("文本层字段解析失败：%s", error)
        text_fields = {}
    fields: Dict[str, List[str]] = _merge_field_tables(grid_fields, text_fields)
    logger.info(
        "表格结构化：结构化字段 %d 个（来源=%s），文本层字段 %d 个，合并后 %d 个",
        len(grid_fields),
        source,
        len(text_fields),
        len(fields),
    )
    return fields


def _normalize_label(value: Any) -> str:
    """标签归一：去空白/标点/括号，便于「线路长约」与「线路长度」互相命中"""
    return re.sub(r"[\s：:=（）()【】\[\]]", "", str(value or ""))


def _is_ordered_subsequence(short_text: str, long_text: str) -> bool:
    """判断 short 是否为 long 的「按序子序列」（用于容忍水印/OCR 插入的杂字，如「唯性编号」↔「唯一性编号」）"""
    if not short_text or not long_text or len(short_text) >= len(long_text):
        return False
    position: int = 0
    for char in long_text:
        if position < len(short_text) and char == short_text[position]:
            position += 1
    return position == len(short_text)


def match_field(fields: Dict[str, List[str]], label: str) -> Tuple[str, str]:
    """在结构化字段表中查找标签，返回 (命中的表格标签, 首个非空值)；未命中返回 ("", "")"""
    if not isinstance(fields, dict) or not label:
        return "", ""
    target: str = _normalize_label(label)
    if not target:
        return "", ""
    for field_label, values in fields.items():
        clean_values: List[str] = [str(value).strip() for value in (values or []) if str(value).strip()]
        if not clean_values:
            continue
        current: str = _normalize_label(field_label)
        if not current:
            continue
        hit: bool = current == target or current in target or target in current
        # 「线路长度」与「线路长约」这类措辞差异：首两字一致且只差 1 字才视为同一字段。
        # 只比首两字会把「检测日期 / 检测类别 / 检测项目」混为一谈，从而取到别的字段的值（错配）。
        if not hit and len(current) >= 2 and len(target) >= 2 and current[:2] == target[:2]:
            if abs(len(current) - len(target)) <= 1 and difflib.SequenceMatcher(None, current, target).ratio() >= 0.7:
                hit = True
        # 水印/OCR 会在表头里插入杂字（「唯 性编号」→「唯性编号」），
        # 表头长度与目标接近且是目标的有序子序列时同样命中
        if (
            not hit
            and len(target) >= 4
            and len(current) >= 4
            and abs(len(current) - len(target)) <= 3
            and _is_ordered_subsequence(current, target)
        ):
            hit = True
        # 水印会把杂字插到表头任意位置（「唯 性编号」+ 水印「一」→「唯性编号一」），
        # 此时有序子序列也匹配不上，退化为相似度判定（阈值较高，避免「检测日期/检测类别」互撞）
        if not hit and len(target) >= 4 and len(current) >= 4 and difflib.SequenceMatcher(None, current, target).ratio() >= 0.8:
            hit = True
        if hit:
            return str(field_label), clean_values[0]
    return "", ""


def lookup_field_value(fields: Dict[str, List[str]], label: str) -> str:
    """在结构化字段表中查找标签对应的首个非空值"""
    return match_field(fields, label)[1]

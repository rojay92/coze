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
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from io import BytesIO

from utils.file.file import File, FileOps

logger = logging.getLogger(__name__)

# 标签结尾：冒号/等号（含全角），说明值被换行拆到了下一行
_LABEL_TAIL_RE = re.compile(r"(?:[:：=]|约为?|为|是|含|不包括|包括|共计|合计)\s*$")
# 缩进/列表起始、章节起始：出现时说明下一行是新的内容块，不能承接上一行标签
_NEXT_BLOCK_RE = re.compile(r"^(?:第[一二三四五六七八九十百零\d]+[章节篇条]|[（(]?[一二三四五六七八九十]+[）)、]|\d{1,2}\s*[.、)）](?!\d)|[-—•·])")
# 表格行分隔符（docx 解析结果用 " | " 连接同一行的多个单元格）
_ROW_SEP_RE = re.compile(r"\s*\|\s*")
# 可作为标签的最大长度（超过视为正文而非字段名）
_MAX_LABEL_LEN = 20
# 承接下一行作为值的最大长度（超过视为正文段落）
_MAX_VALUE_LEN = 30
# 页标记（扫描件 OCR 链路写入），跨页承接时保留标记
_PAGE_MARKER_RE = re.compile(r"【\s*第\s*\d+\s*页\s*】")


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
    """括号内容被换行拆开时逐行拼回（如「（含\\n桥梁12座）」）"""
    joined: List[str] = []
    buffer: str = ""
    for line in lines:
        buffer = f"{buffer}{line.strip()}" if buffer else line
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


def _fields_from_docx(file_obj: File) -> Dict[str, List[str]]:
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


def extract_table_fields(file_obj: Optional[File], text: str = "") -> Dict[str, List[str]]:
    """抽取「标签 → 值」结构化字段表，供真假缺失交叉校验使用

    优先解析 docx 表格结构（列关联最可靠），其余格式回退文本层解析；
    任何异常都只记录日志并返回已解析到的部分，绝不抛出。
    """
    fields: Dict[str, List[str]] = {}
    if file_obj is not None:
        try:
            url: str = str(file_obj.url or "").strip().lower()
            if url.endswith(".docx") or url.endswith(".doc"):
                fields = _fields_from_docx(file_obj)
        except Exception as error:  # noqa: BLE001 - 结构化抽取失败不应中断审核
            logger.warning("表格结构化抽取失败，回退文本层解析：%s", error)
            fields = {}
    if not fields:
        try:
            fields = _fields_from_text(text)
        except Exception as error:  # noqa: BLE001
            logger.warning("文本层字段解析失败：%s", error)
            fields = {}
    return fields


def _normalize_label(value: Any) -> str:
    """标签归一：去空白/标点/括号，便于「线路长约」与「线路长度」互相命中"""
    return re.sub(r"[\s：:=（）()【】\[\]]", "", str(value or ""))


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
        # 「线路长度」与「线路长约」这类措辞差异：首两字一致即视为同一字段
        if not hit and len(current) >= 2 and len(target) >= 2 and current[:2] == target[:2]:
            hit = True
        if hit:
            return str(field_label), clean_values[0]
    return "", ""


def lookup_field_value(fields: Dict[str, List[str]], label: str) -> str:
    """在结构化字段表中查找标签对应的首个非空值"""
    return match_field(fields, label)[1]

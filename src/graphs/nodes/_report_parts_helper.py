"""报告分册合并：把「一份报告拆成多份文件上传」的场景合并成单一全文

业务约定（重要）：
1. 一份报告的多个文件**按上传顺序**即为文档顺序，无需重排；
2. 各份文件的**印刷页码连续**（第1份到第30页，第2份从第31页开始）。

设计要点：
1. 逐份提取（复用 extract_file_text 的健壮链路：文字层 / 多模态OCR / 扫描件逐页OCR兜底），
   单份文件的页标记都是「【第1页】」起的**局部页号**；
2. 页标记平移：全局页 = 物理页序（按份依次累加），因为报告首部常有无页码的封面/声明/目录等
   **前置页**，印刷页码与物理页序会错开固定值；印刷页码只用于「份间首尾相接 / 份内页数」的相对校验；
3. 分页连续性校验：份间印刷页码必须首尾相接、份内抽取页数必须与印刷页码区间一致；
   校验结果只写入 reportPartsStatus（continuityOk/message），**不阻断流程**：
   页码缺页/漏传由下游页码类审核给出结论，避免页脚识别噪声导致整单失败；
4. 印刷页码读不到时（如扫描件无页码、图片分册）降级为「按前序页数累加」并标注 unverified，
   此时同样只记录、不阻断流程（无法判定 ≠ 判定不连续）。
"""
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from coze_coding_utils.runtime_ctx.context import Context

from graphs.nodes._extract_quality_helper import find_empty_slots
from graphs.nodes._input_extract_helper import (
    collect_alt_texts,
    detect_table_layout_pages,
    extract_file_text,
    is_pdf_file,
)
from graphs.nodes._layout_extract_helper import extract_table_fields, normalize_layout_text
from utils.file.file import File

logger = logging.getLogger(__name__)

# 页标记（与下游各节点保持一致，仅平移数字，不改格式）
_PAGE_MARKER_RE = re.compile(r"【第(\d+)页】")
# 页脚完整标注：第X页 共Y页 / 共Y页 第X页
_LABEL_FULL_RE = re.compile(r"第\s*(\d{1,4})\s*页\s*[，,、/]?\s*共\s*(\d{1,4})\s*页")
_LABEL_FULL_REV_RE = re.compile(r"共\s*(\d{1,4})\s*页\s*[，,、/]?\s*第\s*(\d{1,4})\s*页")
# 独占一行的分数式页码：31/60
_LABEL_FRACTION_LINE_RE = re.compile(r"^[（(]?\s*(\d{1,4})\s*/\s*(\d{1,4})\s*[）)]?$")
# 独占一行的简单页码：第31页
_LABEL_SIMPLE_LINE_RE = re.compile(r"^[（(]?\s*第\s*(\d{1,4})\s*页\s*[）)]?$")
# 只在页首/页尾区域内找页脚标注，避免把正文里的「见第3页」误当页码
_FOOTER_SCAN_CHARS = 200
# 页脚行长度上限：超过视为正文句子而非页脚
_FOOTER_LINE_MAX_CHARS = 30
# 表格字段合并时每个标签保留的最大值个数
_MAX_FIELD_VALUES = 20
# 单次工作流允许上传的报告分册数上限
MAX_REPORT_PARTS = 20


def _file_name(file_obj: Optional[File]) -> str:
    """取文件名，用于日志与分册状态展示"""
    url: str = str(getattr(file_obj, "url", "") or "").strip()
    if not url:
        return ""
    return url.rsplit("/", 1)[-1]


def _page_texts(text: str) -> List[Tuple[int, str]]:
    """按页标记切页，返回 [(局部页号, 页文本)]；无页标记时整段视为第 1 页"""
    if not text or not text.strip():
        return []
    marks: List[Any] = list(_PAGE_MARKER_RE.finditer(text))
    if not marks:
        return [(1, text)]
    segments: List[Tuple[int, str]] = []
    for index, match in enumerate(marks):
        end: int = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        segments.append((int(match.group(1)), text[match.start():end]))
    return segments


def _label_of(page_text: str) -> Tuple[Optional[int], Optional[int]]:
    """从单页文本解析页脚标注，返回 (印刷页码, 标注总页数)，取不到返回 (None, None)

    只在页首/页尾扫描，且简单页码/分数式页码要求独占一行，避免把正文中的
    「详见第3页」「2024/06/01」之类的文本误当成页脚标注。
    """
    if not page_text:
        return None, None
    head: str = page_text[:_FOOTER_SCAN_CHARS]
    tail: str = page_text[-_FOOTER_SCAN_CHARS:]
    for candidate in (head, tail):
        matched = _LABEL_FULL_RE.search(candidate)
        if matched:
            return int(matched.group(1)), int(matched.group(2))
        matched = _LABEL_FULL_REV_RE.search(candidate)
        if matched:
            return int(matched.group(2)), int(matched.group(1))
    for candidate in (head, tail):
        for line in candidate.splitlines():
            stripped: str = line.strip()
            if not stripped or len(stripped) > _FOOTER_LINE_MAX_CHARS:
                continue
            fraction = _LABEL_FRACTION_LINE_RE.match(stripped)
            if fraction:
                printed: int = int(fraction.group(1))
                total: int = int(fraction.group(2))
                if 0 < printed <= total:
                    return printed, total
    for candidate in (head, tail):
        for line in candidate.splitlines():
            stripped = line.strip()
            if not stripped or len(stripped) > _FOOTER_LINE_MAX_CHARS:
                continue
            simple = _LABEL_SIMPLE_LINE_RE.match(stripped)
            if simple:
                return int(simple.group(1)), None
    return None, None


def _shift_markers(text: str, offset: int, ensure_marker: bool = False) -> str:
    """把局部页标记【第k页】平移为全局页标记【第k+offset页】

    - 文本已有页标记：逐处加偏移；
    - 文本无页标记且 ensure_marker=True（多份文件场景）：补一个全局页标记，
      否则拼接后该份内容会被算进上一份的最后一页。
    """
    if not text or not text.strip():
        return text
    if _PAGE_MARKER_RE.search(text):
        if offset == 0:
            return text
        return _PAGE_MARKER_RE.sub(lambda match: f"【第{int(match.group(1)) + offset}页】", text)
    if not ensure_marker:
        return text
    return f"【第{offset + 1}页】\n{text.strip()}"


def _merge_field_tables(target: Dict[str, List[str]], extra: Optional[Dict[str, List[str]]]) -> None:
    """把单份文件的「标签→值列表」合并进总表（去重、限长）"""
    for label, values in (extra or {}).items():
        key: str = str(label).strip()
        if not key:
            continue
        bucket: List[str] = target.setdefault(key, [])
        for value in values or []:
            text: str = str(value).strip()
            if text and text not in bucket and len(bucket) < _MAX_FIELD_VALUES:
                bucket.append(text)


def merge_report_parts(ctx: Context, files: Optional[List[File]]) -> Dict[str, Any]:
    """逐份提取报告文件并拼接成单一全文，同时做页标记全局平移与分页连续性校验

    返回：
    - text：拼接后的全文（页标记为全局页）
    - altTexts：各份第二通道文本（页标记已平移），用于空槽交叉核对与页级质量
    - tables / tableFields：表格网格（页码已平移）与「标签→值」字段表
    - tableLayoutPages：多列表格页（全局页）
    - pageRouter：全局页 → (文件, 局部页)，供空槽页图定向核对使用
    - parts：各份文件的页数/印刷页码区间/页偏移（页偏移始终 = 物理页序累加值）
    - status：{partCount, continuityOk, verify, message, warning, parts}
    """
    file_list: List[File] = [item for item in (files or []) if item is not None]
    multi: bool = len(file_list) > 1
    parts_meta: List[Dict[str, Any]] = []
    merged_chunks: List[str] = []
    alt_texts: List[str] = []
    tables: List[Dict[str, Any]] = []
    table_fields: Dict[str, List[str]] = {}
    table_layout_pages: List[int] = []
    page_router: Dict[int, Tuple[File, int]] = {}
    failures: List[str] = []
    warnings: List[str] = []
    accumulated: int = 0
    prev_last_printed: Optional[int] = None

    for index, file_obj in enumerate(file_list, start=1):
        name: str = _file_name(file_obj)
        raw_url: str = str(getattr(file_obj, "url", "") or "").strip()
        if not raw_url:
            failures.append(f"第{index}份文件缺少有效URL")
            continue
        raw_text: str = ""
        try:
            raw_text = extract_file_text(ctx, file_obj)
        except Exception as error:  # noqa: BLE001 - 单份失败不中断，交由连续性校验暴露
            logger.error("第%d份报告文件提取失败（%s）：%s", index, name, error)
            raw_text = ""
        text: str = normalize_layout_text(raw_text) if raw_text else ""
        pages: List[Tuple[int, str]] = _page_texts(text)
        page_count: int = len(pages)
        first_printed: Optional[int] = None
        last_printed: Optional[int] = None
        if pages:
            first_printed, _first_total = _label_of(pages[0][1])
            last_printed, _last_total = _label_of(pages[-1][1])

        # ---- 页偏移：始终按物理页序累加 ----
        # 报告首部常有无页码的封面/声明/目录等前置页，印刷页码会与物理页序错开固定值，
        # 因此「印刷页码 - 1」不能当偏移（否则第 2 份会与第 1 份重叠）；全局页必须等于物理页序，
        # 下游 format_audit 才能用「物理页 - 印刷页」的众数推出正文起点。
        offset: int = accumulated

        # ---- 分页连续性校验（印刷页码只做相对校验，不参与页偏移） ----
        if page_count == 0:
            if multi:
                failures.append(f"第{index}份文件（{name or '未命名'}）未提取到任何文本，无法拼接成完整报告")
        else:
            if first_printed is None or last_printed is None:
                warnings.append(f"第{index}份文件未完整识别页脚印刷页码，分页连续性按页数累加推算")
            if first_printed is not None and last_printed is not None:
                span: int = last_printed - first_printed + 1
                if page_count != span:
                    failures.append(
                        f"第{index}份文件抽取到{page_count}页，与印刷页码区间第{first_printed}-{last_printed}页（{span}页）不一致"
                    )
            if prev_last_printed is not None and first_printed is not None and first_printed != prev_last_printed + 1:
                failures.append(
                    f"第{index}份文件首页印刷页码为第{first_printed}页，与上一份末页第{prev_last_printed}页不连续"
                )
            # 上一份的「末页印刷页码」只要识别到就用于下一份的衔接判断：
            # 首份常含无页码的前置页（封面/目录），其 first_printed 为空但末页页码有效，
            # 若因 first_printed 为空而丢弃该值，会漏掉后续份的缺页判定
            prev_last_printed = last_printed

        # ---- 页标记平移 + 拼接 ----
        shifted: str = _shift_markers(text, offset, ensure_marker=multi)
        if shifted and shifted.strip():
            merged_chunks.append(shifted)

        # ---- 全局页 → (文件, 局部页) 路由 ----
        for local_page, _segment in pages:
            global_page: int = offset + local_page
            if global_page > 0:
                page_router[global_page] = (file_obj, local_page)

        # ---- 第二通道文本（仅当本份存在空槽时采集，成本与单文件一致） ----
        if pages and find_empty_slots(text):
            try:
                for alt in collect_alt_texts(file_obj, text):
                    alt_shifted: str = _shift_markers(alt, offset, ensure_marker=False)
                    if alt_shifted and alt_shifted.strip():
                        alt_texts.append(alt_shifted)
            except Exception as error:  # noqa: BLE001 - 第二通道失败不影响主通道
                logger.warning("第%d份文件第二通道采集失败：%s", index, error)

        # ---- 表格结构化（局部页 → 全局页） ----
        try:
            part_tables: List[Dict[str, Any]] = []
            part_fields: Dict[str, List[str]] = extract_table_fields(file_obj, text, part_tables)
            for table in part_tables:
                page_no: int = int(table.get("page") or 0)
                table["page"] = page_no + offset if page_no > 0 else page_no
                tables.append(table)
            _merge_field_tables(table_fields, part_fields)
        except Exception as error:  # noqa: BLE001 - 表格结构化失败降级，不阻断主链路
            logger.warning("第%d份文件表格结构化失败：%s", index, error)

        # ---- 多列表格页（局部页 → 全局页） ----
        if is_pdf_file(file_obj):
            try:
                for page in detect_table_layout_pages(file_obj):
                    page_no = int(page or 0)
                    if page_no > 0:
                        table_layout_pages.append(page_no + offset)
            except Exception as error:  # noqa: BLE001 - 探测失败仅影响降级提示
                logger.warning("第%d份文件多列表格页探测失败：%s", index, error)

        parts_meta.append(
            {
                "index": index,
                "name": name,
                "pages": page_count,
                "printedStart": first_printed,
                "printedEnd": last_printed,
                "offset": offset,
            }
        )
        accumulated = offset + page_count
        logger.info(
            "报告分册合并：第%d份 %s，抽取 %d 页（印刷页码 %s-%s），页偏移 %d",
            index,
            name or "未命名",
            page_count,
            first_printed if first_printed is not None else "未识别",
            last_printed if last_printed is not None else "未识别",
            offset,
        )

    merged_text: str = "\n\n".join(chunk for chunk in merged_chunks if chunk.strip()).strip()
    status: Dict[str, Any] = {
        "partCount": len(file_list),
        "continuityOk": not failures,
        "verify": "unverified" if warnings else "verified",
        "message": "；".join(failures),
        "warning": "；".join(warnings),
        "parts": parts_meta,
    }
    logger.info(
        "报告分册合并完成：%d 份文件，全文 %d 字符，分页连续性=%s%s",
        len(file_list),
        len(merged_text),
        "通过" if status["continuityOk"] else "不通过",
        f"（{status['message']}）" if failures else "",
    )
    return {
        "text": merged_text,
        "altTexts": alt_texts,
        "tables": tables,
        "tableFields": table_fields,
        "tableLayoutPages": table_layout_pages,
        "pageRouter": page_router,
        "parts": parts_meta,
        "status": status,
    }


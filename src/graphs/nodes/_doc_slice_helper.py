"""长文档分片公共工具

职责：
1. 把报告全文切分为「带页码定位、大小可控」的分片，保证全文 100% 覆盖（替代原来的头尾截断）；
2. 分片正文落 /tmp 缓存文件，图状态里只保留缓存键与统计信息，避免大文本进入 checkpoint；
3. 提供批次划分与读取能力，供分片扫描循环子图消费。

设计要点：
- 优先按【第N页】标记切页（扫描件 OCR 链路会写入该标记），无标记时按换行 + 字符数切分并估算页码；
- 单片目标 7000 字符，超长页/超长行强制在 9000 字符内切断，避免单次入模过长；
- 有效字符过少的分片（目录点线、空白页、纯符号）标记 skip，不送大模型，只计入覆盖度。
"""
import hashlib
import json
import logging
import os
import re
from typing import Any, Dict, List, Tuple

logger = logging.getLogger(__name__)

# 分片缓存目录（可用环境变量覆盖，默认 /tmp）
CACHE_DIR = os.getenv("AUDIT_DOC_CACHE_DIR", "/tmp/audit_doc_cache")

# 单片目标字符数与硬上限
# 页面平均正文约 1500 字符，7000 字符/片可在一片内覆盖约 4-5 页，
# 相比 4500 字符/片可减少约 40% 的模型调用次数（每片一次调用，调用次数直接决定成本）。
TARGET_CHARS = 7000
MAX_CHUNK_CHARS = 9000
# 表格行识别：docx/表格化文本用「 | 」分列，PDF 文本层用多空格分列（≥2 处连续空格）
_TABLE_CELL_SEP_RE = re.compile(r"\s\|\s")
_TABLE_BLANK_RUN_RE = re.compile(r"\s{2,}")
# 单片有效字符下限（去空白/标点后），低于该值视为无可审内容，跳过模型调用
MIN_MEANINGFUL_CHARS = 40
# 统计页数用的平均每页字符数（无页标记时用于估算页码）
AVG_CHARS_PER_PAGE = 1200
# 每个批次并发扫描的分片数（可用环境变量 CHUNK_BATCH_SIZE 覆盖）
BATCH_SIZE = max(1, int(os.environ.get("CHUNK_BATCH_SIZE", "4")))
# 分片结构版本：切分参数（目标/硬上限字符数）变更时递增，读缓存时据此判断是否为旧结构缓存
CHUNK_SCHEMA = 4

# 扫描件 OCR 链路写入的页标记： 【第3页】
_PAGE_MARKER_RE = re.compile(r"【\s*第\s*(\d+)\s*页\s*】")
# 用于计算有效字符的字符集（中文、字母、数字）
_MEANINGFUL_RE = re.compile(r"[\u4e00-\u9fa5A-Za-z0-9]")


def cache_key(text: str, fallback: str = "") -> str:
    """生成分片缓存键：文本 md5 前 16 位（文本为空时退化用业务 ID）"""
    raw = text if isinstance(text, str) and text.strip() else ""
    if raw:
        return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]
    seed = fallback if isinstance(fallback, str) else ""
    return hashlib.md5(seed.encode("utf-8")).hexdigest()[:16] if seed else ""


def _meaningful_chars(text: str) -> int:
    """有效字符数（仅统计中文/字母/数字，用于判定分片是否值得送模型）"""
    return len(_MEANINGFUL_RE.findall(text))


def _page_segments(text: str) -> List[Tuple[int, str]]:
    """按【第N页】标记切页，返回 [(页号, 页文本)]；无标记返回空列表"""
    matches = list(_PAGE_MARKER_RE.finditer(text))
    if not matches:
        return []
    segments: List[Tuple[int, str]] = []
    for index, match in enumerate(matches):
        page_no_raw = match.group(1)
        page_no = int(page_no_raw) if page_no_raw.isdigit() else index + 1
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        segments.append((page_no, text[start:end]))
    return segments


def _is_table_row(line: str) -> bool:
    """判断一行是否为表格行（docx 的「a | b | c」或多空格分列的文本层表格行）"""
    stripped = line.strip()
    if len(stripped) < 8:
        return False
    if len(_TABLE_CELL_SEP_RE.findall(stripped)) >= 2:
        return True
    return len(_TABLE_BLANK_RUN_RE.findall(stripped)) >= 2


def _split_by_chars(text: str, target: int = TARGET_CHARS, hard_limit: int = MAX_CHUNK_CHARS) -> List[str]:
    """无页标记时按行累积切分；单行超长或累计超硬上限时强制切断

    表格保护（不切断表格）：
    - 相邻两行都是表格行时，即使超过目标字符数也继续累积，直到表格结束或逼近硬上限，
      避免把同一张表切成「前片无表头、后片无行标签」的碎片（跨行取值会被误判为同一字段）；
    - 确实必须切开（达到硬上限）时，把表格起始行（表头行）带到下一片开头，保证下一片仍有列名可参照。
    """
    pieces: List[str] = []
    buffer: List[str] = []
    buffer_len = 0
    table_header: str = ""
    prev_is_table = False

    def flush() -> None:
        nonlocal buffer, buffer_len
        if buffer:
            pieces.append("".join(buffer))
            buffer = []
            buffer_len = 0

    for line in text.splitlines(keepends=True):
        line_len = len(line)
        if line_len > hard_limit:
            # 超长行（如整段表格或 OCR 输出）先冲刷缓冲，再按硬上限切片
            flush()
            for start in range(0, line_len, hard_limit):
                pieces.append(line[start:start + hard_limit])
            table_header = ""
            prev_is_table = False
            continue
        is_table = _is_table_row(line)
        if buffer and buffer_len + line_len > target:
            inside_table = prev_is_table and is_table
            if not inside_table or buffer_len + line_len > hard_limit:
                flush()
                # 断表续接：切片从表格中间开始时，补回表头行，避免下一片丢失列名
                if is_table and table_header:
                    buffer.append(table_header)
                    buffer_len += len(table_header)
        if is_table and not prev_is_table:
            table_header = line
        buffer.append(line)
        buffer_len += line_len
        if buffer_len >= hard_limit:
            flush()
        prev_is_table = is_table
    flush()
    return [piece for piece in pieces if piece.strip()]


def _estimated_spans(piece_len: int, page_start: int, page_end: int) -> List[Dict[str, int]]:
    """无页标记时按页数均分字符区间，生成近似 page_spans（页码本身为估算值）"""
    if piece_len <= 0 or page_start <= 0 or page_end < page_start:
        return []
    page_total: int = page_end - page_start + 1
    step: float = piece_len / page_total
    spans: List[Dict[str, int]] = []
    for index in range(page_total):
        start: int = int(round(index * step))
        end: int = piece_len if index == page_total - 1 else int(round((index + 1) * step))
        spans.append({"page": page_start + index, "start": start, "end": end})
    return spans


def _mark_estimated_piece(piece: str, page_start: int, page_end: int) -> str:
    """无页标记文档：按估算页码在每页推算起点插入【第N页】锚（页码为估算值）"""
    spans = _estimated_spans(len(piece), page_start, page_end)
    if not spans:
        return piece
    out: List[str] = []
    cursor = 0
    for span in spans:
        start = int(span.get("start", 0) or 0)
        if start > cursor:
            out.append(piece[cursor:start])
            cursor = start
        if not out or not out[-1].startswith("【第"):
            out.append(f"【第{int(span.get('page', 0) or 0)}页】\n")
    out.append(piece[cursor:])
    return "".join(out)


def _merge_pages_into_chunks(segments: List[Tuple[int, str]]) -> List[Dict[str, Any]]:
    """把页文本按目标字符数合并为分片，记录页码范围与页内字符区间

    page_spans 记录「分片正文中该页所占的 [start, end) 偏移」，供下游判重规则把命中的行
    反查回真实页码，避免拿「分片页范围」冒充「问题所在页」。
    """
    chunks: List[Dict[str, Any]] = []
    buffer: List[str] = []
    marked_buffer: List[str] = []
    buffer_len = 0
    page_start = 0
    page_end = 0
    spans: List[Dict[str, int]] = []

    def flush() -> None:
        nonlocal buffer, marked_buffer, buffer_len, page_start, page_end, spans
        if not buffer:
            return
        content = "".join(buffer)
        chunks.append(
            {
                "pages": str(page_start) if page_start == page_end else f"{page_start}-{page_end}",
                "page_start": page_start,
                "page_end": page_end,
                "page_spans": spans,
                "text": content,
                # 仅供模型阅读的版本：带【第N页】页锚，让模型能引用真实页码（规则仍用 text）
                "text_marked": "".join(marked_buffer),
            }
        )
        buffer = []
        marked_buffer = []
        buffer_len = 0
        page_start = 0
        page_end = 0
        spans = []

    for page_no, page_text in segments:
        if len(page_text) > MAX_CHUNK_CHARS:
            # 单页超长：先冲刷已有缓冲，再把该页拆成若干分片，页号保持一致
            flush()
            for piece in _split_by_chars(page_text, target=TARGET_CHARS, hard_limit=MAX_CHUNK_CHARS):
                chunks.append(
                    {
                        "pages": str(page_no),
                        "page_start": page_no,
                        "page_end": page_no,
                        "page_spans": [{"page": page_no, "start": 0, "end": len(piece)}],
                        "text": piece,
                        "text_marked": f"【第{page_no}页】\n{piece}",
                    }
                )
            continue
        if buffer_len + len(page_text) > TARGET_CHARS and buffer:
            flush()
        if not buffer:
            page_start = page_no
        page_end = page_no
        spans.append({"page": page_no, "start": buffer_len, "end": buffer_len + len(page_text)})
        buffer.append(page_text)
        marked_buffer.append(f"【第{page_no}页】\n{page_text}")
        buffer_len += len(page_text)
    flush()
    return chunks


def _clean_spans(raw: Any) -> List[Dict[str, int]]:
    """校验并归一页内字符区间，丢弃脏数据（缺页号/区间非法）"""
    spans: List[Dict[str, int]] = []
    if not isinstance(raw, list):
        return spans
    for item in raw:
        if not isinstance(item, dict):
            continue
        page = item.get("page")
        start = item.get("start")
        end = item.get("end")
        if not isinstance(page, int) or page <= 0:
            continue
        if not isinstance(start, int) or not isinstance(end, int) or end <= start:
            continue
        spans.append({"page": page, "start": start, "end": end})
    return spans


def build_slices(
    text: str,
    fallback_key: str = "",
    skip_cover: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """构建分片列表与统计信息

    skip_cover: 为 True 时不把封面页（第1页）切进任何分片——封面由「封面审核」节点单独审核，
    避免内容格式审核重复判断封面字段（如把封面字段判成缺失）。

    返回：
    - chunks: [{chunk_id, pages, page_start, page_end, char_start, char_end, text, meaningful_chars, skip}]
    - stats: {total_chars, page_count, page_source, chunk_count, batch_count, skipped_chunks, target_chars}
    """
    raw = text if isinstance(text, str) else ""
    total_chars = len(raw)
    segments = _page_segments(raw)

    if segments:
        page_source = "marker"
        page_count = max(page_no for page_no, _ in segments)
        if skip_cover:
            # 封面页不参与切分（页数统计仍按全文，保证页码基准不变）
            segments = [(page_no, page_text) for page_no, page_text in segments if page_no != 1]
        raw_chunks = _merge_pages_into_chunks(segments)
    else:
        page_source = "estimated"
        page_count = max(1, round(total_chars / AVG_CHARS_PER_PAGE)) if total_chars else 0
        raw_chunks = []
        cursor = 0
        for piece in _split_by_chars(raw):
            piece_len = len(piece)
            page_start = min(page_count, cursor // AVG_CHARS_PER_PAGE + 1) if page_count else 0
            page_end = min(page_count, max(page_start, (cursor + piece_len - 1) // AVG_CHARS_PER_PAGE + 1))
            raw_chunks.append(
                {
                    "pages": str(page_start) if page_start == page_end else f"{page_start}-{page_end}",
                    "page_start": page_start,
                    "page_end": page_end,
                    # 无页标记时页码本身是估算值，按页数均分字符区间作为近似映射
                    "page_spans": _estimated_spans(piece_len, page_start, page_end),
                    "text": piece,
                    "text_marked": _mark_estimated_piece(piece, page_start, page_end),
                }
            )
            cursor += piece_len

    chunks: List[Dict[str, Any]] = []
    cursor = 0
    for index, item in enumerate(raw_chunks, start=1):
        content = str(item.get("text", "") or "")
        if not content.strip():
            continue
        meaningful = _meaningful_chars(content)
        chunks.append(
            {
                "chunk_id": index,
                "pages": str(item.get("pages", "") or ""),
                "page_start": int(item.get("page_start", 0) or 0),
                "page_end": int(item.get("page_end", 0) or 0),
                "page_spans": _clean_spans(item.get("page_spans")),
                "text_marked": str(item.get("text_marked", "") or "") or content,
                "char_start": cursor,
                "char_end": cursor + len(content),
                "text": content,
                "meaningful_chars": meaningful,
                "skip": meaningful < MIN_MEANINGFUL_CHARS,
            }
        )
        cursor += len(content)

    stats: Dict[str, Any] = {
        "total_chars": total_chars,
        "page_count": page_count,
        "page_source": page_source,
        "chunk_count": len(chunks),
        "batch_count": (len(chunks) + BATCH_SIZE - 1) // BATCH_SIZE if chunks else 0,
        "skipped_chunks": sum(1 for chunk in chunks if chunk.get("skip")),
        "target_chars": TARGET_CHARS,
        "cache_key": cache_key(raw, fallback_key),
        "chunk_schema": CHUNK_SCHEMA,
    }
    return chunks, stats


def cache_file_path(key: str) -> str:
    """分片缓存文件路径"""
    safe_key = re.sub(r"[^0-9a-zA-Z_-]", "", key or "") or "empty"
    return os.path.join(CACHE_DIR, f"doc_{safe_key}.json")


def save_chunks(key: str, chunks: List[Dict[str, Any]], stats: Dict[str, Any]) -> str:
    """把分片正文写入 /tmp 缓存文件，返回文件路径（写入失败不抛异常，由调用方降级）"""
    if not key:
        return ""
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = cache_file_path(key)
    payload: Dict[str, Any] = {"stats": stats, "chunks": chunks}
    with open(path, "w", encoding="utf-8") as fd:
        json.dump(payload, fd, ensure_ascii=False)
    return path


def load_chunks(key: str) -> Dict[str, Any]:
    """读取分片缓存，失败或不存在返回空字典"""
    if not key:
        return {}
    path = cache_file_path(key)
    if not os.path.exists(path):
        logger.warning("分片缓存不存在: %s", path)
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fd:
            payload: Any = json.load(fd)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("分片缓存读取失败(%s): %s", path, exc)
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def get_batch(cache_key_value: str, batch_index: int, batch_size: int = BATCH_SIZE) -> List[Dict[str, Any]]:
    """按批次下标取出分片列表"""
    payload = load_chunks(cache_key_value)
    chunks = payload.get("chunks")
    if not isinstance(chunks, list):
        return []
    start = max(0, batch_index) * batch_size
    end = start + batch_size
    return [chunk for chunk in chunks[start:end] if isinstance(chunk, dict)]


def build_coverage(
    stats: Dict[str, Any],
    scanned: int,
    failed: int,
    covered_chars: int,
    prescreened: int = 0,
    deep_scanned: int = 0,
    skipped_by_prescreen: int = 0,
) -> Dict[str, Any]:
    """构建分片扫描统计对象，供审核结论透出「是否覆盖全文」"""
    total_chars = int(stats.get("total_chars", 0) or 0)
    chunk_count = int(stats.get("chunk_count", 0) or 0)
    skipped = int(stats.get("skipped_chunks", 0) or 0)
    coverage: Dict[str, Any] = {
        "total_chars": total_chars,
        "covered_chars": covered_chars,
        "omitted_chars": max(0, total_chars - covered_chars),
        "truncated": False,
        "chunk_max_chars": MAX_CHUNK_CHARS,
        "page_count": int(stats.get("page_count", 0) or 0),
        "page_source": str(stats.get("page_source", "") or ""),
        "total_chunks": chunk_count,
        "scanned_chunks": scanned,
        "failed_chunks": failed,
        "skipped_chunks": skipped,
        "prescreened_chunks": prescreened,
        "deep_scanned_chunks": deep_scanned,
        "prescreen_skipped_chunks": skipped_by_prescreen,
    }
    return coverage
